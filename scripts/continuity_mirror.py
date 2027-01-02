"""Online full-disk migration of a running QEMU VM. No suspend or automatic rollback."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import time

from continuity_contract import Object, count, encode, fields, identifier, load, pattern, require, timestamp
from continuity_live import lock
from continuity_qmp import Monitor, open_monitor
from continuity_volume_media import regular, sync


def private(path: Path) -> None:
    regular(path)
    info = path.stat()
    require(info.st_uid == os.geteuid() and not info.st_mode & 0o022, "insecure storage path")


def device_binding(row: Object, source: bool) -> Path:
    path = Path(row["source" if source else "target"])
    private(path)
    info = path.stat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == row["bytes"], "disk drift")
    require((info.st_dev, info.st_ino) == ((row["dev"], row["ino"]) if source else row["identity"]),
            "disk identity drift")
    return path


def validate(plan: Object) -> Object:
    require(identifier(plan["vm_uid"]) not in {plan["batch_id"], plan["cluster_id"]}, "overlapping IDs")
    count(plan["pid"], 2**31 - 1)
    count(plan["speed_mib"], 4096)
    path = Path(plan["mapping"])
    private(path)
    private(path.parent)
    require(path.stat().st_nlink == 1, "shared mapping")
    before = load(path, plan["mapping_sha256"])
    fields(before, "vm_uid state devices generation")
    count(before["generation"], 2**31 - 2)
    require(before["vm_uid"] == plan["vm_uid"] and before["state"] == "ready", "boot mapping not ready")
    disks = plan["disks"]
    require(isinstance(disks, list) and 1 <= len(disks) <= 16, "invalid disk set")
    unique = {path, Path(plan["output"]), Path(plan["qmp"])}
    usage: dict[int, int] = {}
    for row in disks:
        fields(row, "device source target dev ino bytes")
        pattern(row["device"], r"[A-Za-z][A-Za-z0-9_-]{0,30}")
        for key in ("source", "target"):
            pattern(row[key], r"/[A-Za-z0-9._/-]{1,500}")
            disk = Path(row[key])
            require(disk not in unique and disk.name and disk.name != "..", "path overlap")
            unique.add(disk)
            private(disk.parent)
        count(row["bytes"], 16 * 1024**4)
        require(row["bytes"] % 512 == 0, "unaligned image")
        device_binding(row, True)
        target = Path(row["target"])
        require(not os.path.lexists(target), "occupied target")
        device = target.parent.stat().st_dev
        usage[device] = usage.get(device, 0) + row["bytes"]
        require(shutil.disk_usage(target.parent).free > usage[device] + 1024**2, "insufficient capacity")
    expected = {d["device"]: d["source"] for d in disks}
    require(len(expected) == len(disks) and expected == before["devices"], "incomplete device map")
    return before


def verify_open(pid: int, path: Path) -> None:
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            if fd.samefile(path):
                return
        except FileNotFoundError:
            continue  # QEMU closes unrelated descriptors while the guest is active.
    raise ValueError("image no longer open")


def verify_vm(qmp: Monitor, plan: Object, changed: set[str]) -> None:
    status = qmp.call("query-status")
    require(status["running"] is True and status["status"] == "running", "VM not running")
    require(qmp.call("query-uuid")["UUID"] == plan["vm_uid"], "VM identity changed")
    rows = qmp.call("query-block")
    devices = {row["device"]: row["inserted"] for row in rows if row.get("inserted")}
    require(set(devices) == {row["device"] for row in plan["disks"]}, "device set changed")
    for row in plan["disks"]:
        disk = devices[row["device"]]
        image = disk["image"]
        path = device_binding(row, row["device"] not in changed)
        require(disk["file"] == str(path) and disk["drv"] == image["format"] == "raw"
                and disk["ro"] is False and image["virtual-size"] == row["bytes"]
                and not image.get("backing-filename") and not disk.get("cache", {}).get("no-flush"),
                "unsupported disk or unexpected mapping")
        verify_open(plan["pid"], path)


def current(plan: Object, deadline: float) -> None:
    require(time.monotonic() < deadline and timestamp(plan["approved_at"]) <= datetime.now(timezone.utc)
            < timestamp(plan["expires_at"]), "approval not active")


def preflight(plan: Object) -> None:
    validate(plan)
    with open_monitor(plan, time.monotonic() + plan["timeout_seconds"]) as qmp:
        verify_vm(qmp, plan, set())
        require(not qmp.call("query-block-jobs"), "other jobs active")


def mapping(plan: Object, prior: Object, updated: Object) -> None:
    path = Path(plan["mapping"])
    require(json.loads(path.read_bytes()) == prior, "boot mapping changed")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(encode(updated))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, path)
    sync(path.parent)
    require(path.read_bytes() == encode(updated), "boot mapping not durable")


def stage(plan: Object, deadline: float) -> None:
    for row in plan["disks"]:
        current(plan, deadline)
        path = Path(row["target"])
        with path.open("xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            os.posix_fallocate(stream.fileno(), 0, row["bytes"])
            os.fsync(stream.fileno())
            info = os.fstat(stream.fileno())
            row["identity"] = (info.st_dev, info.st_ino)
        sync(path.parent)


def jobs(qmp: Monitor, expected: set[str], completing: str | None = None) -> dict:
    active = {item["device"]: item for item in qmp.call("query-block-jobs")}
    require(set(active) == expected or (completing is not None and set(active) == expected - {completing}),
            "unexpected job set")
    for item in active.values():
        require(item["type"] == "mirror" and item["io-status"] == "ok" and not item["paused"],
                "mirror not healthy")
    return active


def migrate(qmp: Monitor, plan: Object, deadline: float, log: Callable[[str], None]) -> None:
    remaining = set()
    changed: set[str] = set()
    for i, row in enumerate(plan["disks"]):
        log("mirroring_" + row["device"])
        job = f"move-{plan['batch_id']}-{i}"
        row["job"] = job
        current(plan, deadline)
        device_binding(row, False)
        qmp.call("drive-mirror", **{"device": row["device"], "job-id": job, "sync": "full",
            "target": row["target"], "format": "raw", "mode": "existing", "speed": plan["speed_mib"] * 1024**2,
            "on-source-error": "report", "on-target-error": "report"})
        remaining.add(job)
    while True:
        current(plan, deadline)
        if all(item["ready"] for item in jobs(qmp, remaining).values()):
            break
        time.sleep(.2)
    log("group_synchronized")
    for row in plan["disks"]:
        verify_vm(qmp, plan, changed)
        require(all(item["ready"] for item in jobs(qmp, remaining).values()), "group no longer ready")
        verify_open(plan["pid"], device_binding(row, False))
        log("pivoting_" + row["device"])
        current(plan, deadline)
        qmp.call("block-job-complete", device=row["job"])
        while row["job"] in jobs(qmp, remaining, row["job"]):
            current(plan, deadline)
            time.sleep(.1)
        remaining.remove(row["job"])
        changed.add(row["device"])
        verify_vm(qmp, plan, changed)
        log("verified_" + row["device"])


def run(plan: Object, output: Path, log: Callable[[str], None]) -> Object:
    deadline = time.monotonic() + plan["timeout_seconds"]
    with ExitStack() as stack:
        lock([Path(plan["mapping"]).parent], stack)
        before = validate(plan)
        qmp = stack.enter_context(open_monitor(plan, deadline))
        verify_vm(qmp, plan, set())
        require(not qmp.call("query-block-jobs"), "other jobs active")
        stage(plan, deadline)
        blocked = {**before, "state": "blocked", "batch_id": plan["batch_id"]}
        log("blocking_restart")
        current(plan, deadline)
        mapping(plan, before, blocked)
        migrate(qmp, plan, deadline, log)
        updated = {**before, "generation": before["generation"] + 1,
                   "devices": {row["device"]: row["target"] for row in plan["disks"]}}
        log("saving_boot_mapping")
        current(plan, deadline)
        mapping(plan, blocked, updated)
        return {"status": "mirror_ready", "vm_uid": plan["vm_uid"], "generation": updated["generation"],
                "devices": sorted(updated["devices"]), "bytes": sum(d["bytes"] for d in plan["disks"])}
