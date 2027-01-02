"""Fenced handover of two to sixteen pre-mounted independent RWX claims."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
import os
from pathlib import Path
import shutil
import stat

from continuity_contract import Object, digest, require
from continuity_delta import Transfer, scan
import continuity_kube as kube
from continuity_volume import check_mount
from continuity_volume_media import regular


def validate(plan: Object, output: Path) -> None:
    identities = {plan["cluster_id"], plan["batch_id"]}
    mounts: list[Path] = []
    for side in (plan["source"], plan["target"]):
        kube.validate_side(side, identities)
        for vol in side["volumes"]:
            path = Path(vol["mount"])
            regular(path)
            require(path.is_dir() and path != Path("/"), "dedicated volume required")
            require(not any(path.is_relative_to(p) or p.is_relative_to(path) for p in [output, *mounts]),
                    "overlapping paths")
            mounts.append(path)
    for side in (plan["source"], plan["target"]):
        for key in ("ca", "token_file"):
            path = Path(side[key])
            require(".." not in path.parts and not any(path.is_relative_to(p) for p in mounts),
                    "credentials inside volume")
    require(len(plan["source"]["volumes"]) == len(plan["target"]["volumes"]), "unpaired volumes")
    require(plan["source"]["server"] != plan["target"]["server"], "overlapping API servers")


def mount_identity(root: Path, read_only: bool) -> str:
    check_mount(root, read_only)
    rows = Path("/proc/self/mountinfo").read_text(encoding="utf8").splitlines()
    row, = [line.split() for line in rows if line.split()[4] == root.as_posix()]
    separator = row.index("-")
    require(row[3] == "/", "whole volume mount required")
    # Do not include the path or read/write flag: an alias must produce the same identity.
    return digest("\n".join((row[2], row[3], row[separator + 1], row[separator + 2])).encode())


def check_roots(plan: Object) -> None:
    roots = set()
    for key in ("source", "target"):
        for vol in plan[key]["volumes"]:
            path = Path(vol["mount"])
            require(mount_identity(path, key == "source") == vol["mount_sha256"], "mount identity drift")
            info = path.stat()
            require((info.st_dev, info.st_ino) not in roots, "aliased volume root")
            roots.add((info.st_dev, info.st_ino))


def transfers(plan: Object) -> list[Transfer]:
    source, target = plan["source"]["volumes"], plan["target"]["volumes"]
    return [Transfer(Path(s["mount"]), Path(t["mount"]), plan["batch_id"])
            for s, t in zip(source, target, strict=True)]


def preflight(plan: Object) -> None:
    check_roots(plan)
    kube.observed(plan["source"], 1)
    kube.observed(plan["target"], 0)
    for item in transfers(plan):
        require(not os.listdir(item.target) and os.access(item.target, os.W_OK), "writable empty target required")
        entries = [info.st_size for _, _, info in scan(item.source, True) if stat.S_ISREG(info.st_mode)]
        require(bool(entries) and shutil.disk_usage(item.target).free >= sum(entries) + 65536,
                "empty source or insufficient capacity")


def lock(roots: list[Path], stack: ExitStack) -> None:
    import fcntl

    for path in sorted(roots):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def run(plan: Object, output: Path, log: Callable[[str], None]) -> Object:
    source, target = plan["source"], plan["target"]
    group = transfers(plan)
    with ExitStack() as stack:
        lock([path for item in group for path in (item.source, item.target)], stack)
        check_roots(plan)
        for index, item in enumerate(group):
            log(f"precopy_{index}")
            item.precopy()
        check_roots(plan)
        kube.observed(target, 0)
        meta = kube.observed(source, 1)
        log("stopping_source")
        kube.scale(source, meta, 0)
        kube.observed(source, 0, plan["timeout_seconds"])
        log("source_stopped")
        kube.observed(target, 0)
        check_roots(plan)
        for index, item in enumerate(group):
            log(f"delta_{index}")
            item.catch_up()
        kube.observed(source, 0)
        kube.observed(target, 0)
        check_roots(plan)
        for index, item in enumerate(group):
            log(f"publish_{index}")
            item.promote()
        log("verifying_group")
        results = [item.verify() for item in group]
        check_roots(plan)
        meta = kube.observed(target, 0)
        kube.observed(source, 0)
        log("activating_target")
        kube.scale(target, meta, 1)
        kube.observed(target, 1, plan["timeout_seconds"])
        kube.observed(source, 0)
        log("target_ready")
        return {"status": "target_ready", "source_uid": source["cluster_uid"],
                "target_uid": target["cluster_uid"], "volumes": results}
