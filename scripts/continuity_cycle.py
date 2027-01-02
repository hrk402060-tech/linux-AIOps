"""Replicate, move HAProxy ingress and return to a verified primary after consecutive healthy checks."""
from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import socket
import stat
import tempfile
import time

from continuity_contract import Object, count, identifier, pattern, require
import continuity_gate as gate
import continuity_replica as replica
import continuity_takeover as cold
from continuity_volume_media import regular, sync


def command(root: Path, request: str) -> str:
    path = root / "admin.sock"
    regular(path)
    info = path.stat()
    require(stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
            "untrusted HAProxy management socket")
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(3)
        client.connect(str(path))
        client.sendall(request.encode("ascii") + b"\n")
        client.shutdown(socket.SHUT_WR)
        return client.recv(4097, socket.MSG_WAITALL).decode("ascii").strip()


def verify_proxy(root: Path, label: str) -> None:
    routes = root / "routes.map"
    regular(routes)
    require(routes.stat().st_size < 128 and routes.read_bytes() == f"app {label}\n".encode(), "persistent map drift")
    entry = command(root, f"show map {routes}")
    pattern(entry, f"0x[0-9a-f]+ app {label}")


def switch_proxy(root: Path, previous: str, target: str) -> None:
    verify_proxy(root, previous)
    routes = root / "routes.map"
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as out:
        out.write(f"app {target}\n".encode())
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, routes)
    sync(root)
    require(command(root, f"set map {routes} app {target}") == "", "HAProxy map refused")
    verify_proxy(root, target)


def ready(plan: Object, recovery: Object, site: str, public: bool = False) -> bool:
    root = Path(plan["gateway"])
    path = root / ("public.sock" if public else site + ".sock")
    try:
        regular(path)
        status, payload = gate.health(path)
    except (FileNotFoundError, ConnectionRefusedError, TimeoutError):
        return False
    require(payload["site"] == site and payload["cluster_uid"] == recovery["cluster_uid"], "endpoint drift")
    if status != 200:
        return False
    view = replica.read(root, plan["stream"], site)
    batch = recovery["batch_id"] if site == plan["target_id"] else None
    require(payload["recovery_batch"] == batch and type(payload["checkpoint"]) is int
            and payload["checkpoint"] == view["checkpoint"] and payload["marker_sha256"] == view["marker_sha256"],
            "endpoint checkpoint mismatch")
    return True


def preflight(plan: Object) -> None:
    cold.validate(plan)
    count(plan["returns"], 30)
    require(plan["returns"] >= 2 and plan["generation"] <= 2**31 - 3, "invalid return criteria")
    require(identifier(plan["stream"]) not in {plan["source_id"], plan["target_id"]}, "stream overlap")
    pattern(plan["gateway"], r"/[A-Za-z0-9_./-]+")
    deadline = time.monotonic() + plan["timeout_seconds"]
    recovery = cold.recovered(plan, deadline)
    root = Path(plan["gateway"])
    with gate.exclusive(root, 3):
        grant = gate.grant(root, plan["source_id"], plan["generation"])
        verify_proxy(root, "primary")
        seq, _ = replica.tip(root, plan["stream"], plan["checkpoint"], plan["marker_sha256"])
        require(seq == grant["checkpoint"] and ready(plan, recovery, plan["target_id"]), "standby not ready")
        cold.current(plan, deadline)


def reconcile(plan: Object, back: bool) -> int:
    root = Path(plan["gateway"])
    seq, sha = replica.tip(root, plan["stream"], plan["checkpoint"], plan["marker_sha256"])
    site = plan["source_id" if back else "target_id"]
    copied = replica.follow(root, plan["stream"], site)
    result = replica.read(root, plan["stream"], site)
    require(result["checkpoint"] == seq and result["marker_sha256"] == sha, "replica did not converge")
    return copied


def promote(plan: Object, recovery: Object, deadline: float, back: bool, log: Callable[[str], None]) -> None:
    root = Path(plan["gateway"])
    old, new = ("standby", "primary") if back else ("primary", "standby")
    site = plan["source_id" if back else "target_id"]
    previous = plan["target_id" if back else "source_id"]
    grant = gate.grant(root, previous, plan["generation"] + int(back))
    require(ready(plan, recovery, previous) == back and ready(plan, recovery, site), "site state changed")
    verify_proxy(root, old)
    next_owner = {**grant, "site": site, "generation": grant["generation"] + 1, "active": False}
    cold.current(plan, deadline)
    log("fencing_" + old)
    gate.persist(root, next_owner)
    log("switching_to_" + new)
    cold.current(plan, deadline)
    switch_proxy(root, old, new)
    gate.route(root, site)
    require(ready(plan, recovery, site, True), "business ingress unavailable")
    verify_proxy(root, new)
    cold.current(plan, deadline)
    gate.persist(root, {**next_owner, "active": True})
    gate.grant(root, site, next_owner["generation"])
    log(new + "_verified")


def watch(plan: Object, deadline: float, back: bool, log: Callable[[str], None]) -> int:
    root = Path(plan["gateway"])
    previous = plan["target_id" if back else "source_id"]
    threshold = plan["returns" if back else "failures"]
    recovery = cold.load(Path(plan["recovery"]), plan["recovery_sha256"])
    passes = copied = 0
    while True:
        cold.current(plan, deadline)
        with gate.exclusive(root, 3):
            gate.grant(root, previous, plan["generation"] + int(back))
            verify_proxy(root, "standby" if back else "primary")
            copied += reconcile(plan, back)
            observed = ready(plan, recovery, plan["source_id"])
            passes = passes + 1 if observed == back else 0
        if passes >= threshold:
            if not back:
                recovery = cold.recovered(plan, deadline)
            with gate.exclusive(root, 3):
                copied += reconcile(plan, back)
                promote(plan, recovery, deadline, back, log)
            return copied
        time.sleep(min(plan["interval_seconds"], max(0, deadline - time.monotonic())))


def run(plan: Object, output: Path, log: Callable[[str], None]) -> Object:
    deadline = time.monotonic() + plan["timeout_seconds"]
    log("replicating_to_standby")
    outbound = watch(plan, deadline, False, log)
    log("replicating_to_primary")
    returned = watch(plan, deadline, True, log)
    return {"status": "returned", "site": plan["source_id"], "generation": plan["generation"] + 2,
            "forward_records": outbound, "return_records": returned, "stream": plan["stream"]}
