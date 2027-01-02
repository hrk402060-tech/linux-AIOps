"""Promote one recovered site after independent revalidation of authority, guests and service."""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import os
from pathlib import Path
import time
from xml.etree import ElementTree as ET

from continuity_contract import Object, count, identifier, load, pattern, require, timestamp
import continuity_gate as gate
import continuity_libvirt as cold
from continuity_volume_media import regular


def validate(plan: Object) -> None:
    root = Path(plan["gateway"])
    gate.private(root)
    require(not Path(plan["output"]).is_relative_to(root), "output inside gateway")
    regular(Path(plan["recovery"]))
    for key in ("recovery_sha256", "receipt_sha256", "marker_sha256"):
        pattern(plan[key], "[a-f0-9]{64}")
    require(len({identifier(plan[k]) for k in ("cluster_id", "batch_id", "source_id", "target_id")}) == 4,
            "identity overlap")
    count(plan["generation"], 2**31 - 2)
    count(plan["interval_seconds"], 60)
    count(plan["failures"], 30)
    require(plan["failures"] >= 2 and type(plan["checkpoint"]) is int and 0 <= plan["checkpoint"] < 2**63 - 1,
            "unsafe trigger")
    require(len(os.fsencode(root)) < 65, "socket path too long")


def recovered(plan: Object, deadline: float) -> Object:
    recovery = load(Path(plan["recovery"]), plan["recovery_sha256"])
    require(recovery["mode"] == "cluster" and recovery["cluster_id"] == plan["cluster_id"]
            and recovery["cluster_revision"] == plan["cluster_revision"] and recovery["workloads"]
            and recovery["batch_id"] != plan["batch_id"], "wrong restoration")
    directory = Path(recovery["output"])
    regular(directory)
    receipt = load(directory / "result.json", plan["receipt_sha256"])
    inventory = cold.load_inventory(recovery)
    network = cold.prefix(recovery)
    expected = {"status": "isolated_ready", "network": network, "manifest_sha256": plan["recovery_sha256"],
                "bundle_id": inventory.bundle_id, "nodes_ready": len(inventory.nodes),
                "etcd_healthy": sum(node.etcd for node in inventory.nodes), "claims_bound": len(recovery["claims"]),
                "deployments_ready": len(recovery["workloads"])}
    for key in ("mode", "cluster_id", "batch_id", "cluster_revision", "cluster_uid"):
        expected[key] = recovery[key]
    require(all(receipt[k] == v for k, v in expected.items()), "inconsistent restoration")
    cold.isolated(network)
    for node in inventory.nodes:
        vm = network + "-" + node.id
        path = directory / (vm + ".xml")
        regular(path)
        require(path.stat().st_size < 2**20, "excessive VM metadata")
        uuid = ET.parse(path).findtext("uuid", "")
        require(cold.virsh("domuuid", vm) == identifier(uuid) and cold.virsh("domstate", vm) == "running",
                "guest identity or state changed")
    require(cold.probe(recovery, inventory, deadline), "candidate not ready")
    return recovery


def standby(plan: Object, recovery: Object, ingress: bool = False) -> None:
    root = Path(plan["gateway"])
    path = root / ("active.sock" if ingress else plan["target_id"] + ".sock")
    if ingress:
        require(os.readlink(path) == plan["target_id"] + ".sock", "wrong ingress")
    else:
        regular(path)
    status, body = gate.health(path)
    require(status == 200 and type(body["checkpoint"]) is int and body == {
        "cluster_uid": recovery["cluster_uid"], "site": plan["target_id"],
        "checkpoint": plan["checkpoint"], "recovery_batch": recovery["batch_id"],
        "marker_sha256": plan["marker_sha256"],
    }, "business checkpoint not confirmed")


def failed(plan: Object, recovery: Object) -> bool:
    root = Path(plan["gateway"])
    grant = gate.grant(root, plan["source_id"], plan["generation"])
    require(grant["checkpoint"] == plan["checkpoint"], "new primary write")
    path = root / (plan["source_id"] + ".sock")
    require(not path.is_symlink(), "untrusted primary")
    try:
        status, body = gate.health(path)
    except (ConnectionRefusedError, FileNotFoundError, TimeoutError):
        return True
    require(body["site"] == plan["source_id"] and body["cluster_uid"] == recovery["cluster_uid"],
            "source identity changed")
    return status == 503


def current(plan: Object, deadline: float) -> None:
    require(time.monotonic() < deadline and timestamp(plan["approved_at"]) <= datetime.now(timezone.utc)
            < timestamp(plan["expires_at"]), "approval not active")


def preflight(plan: Object) -> None:
    validate(plan)
    deadline = time.monotonic() + plan["timeout_seconds"]
    recovery = recovered(plan, deadline)
    standby(plan, recovery)
    failed(plan, recovery)
    current(plan, deadline)


def run(plan: Object, output: Path, log: Callable[[str], None]) -> Object:
    deadline = time.monotonic() + plan["timeout_seconds"]
    recovery = load(Path(plan["recovery"]), plan["recovery_sha256"])
    root = Path(plan["gateway"])
    failures = 0
    while failures < plan["failures"]:
        current(plan, deadline)
        failures = failures + 1 if failed(plan, recovery) else 0
        if failures:
            log(f"primary_failure_{failures}")
        if failures < plan["failures"]:
            time.sleep(min(plan["interval_seconds"], max(0, deadline - time.monotonic())))
    log("checking_restored_site")
    recovery = recovered(plan, deadline)
    with gate.exclusive(root):
        standby(plan, recovery)
        require(failed(plan, recovery), "primary recovered")
        current(plan, deadline)
        next_grant = {"site": plan["target_id"], "generation": plan["generation"] + 1,
                      "checkpoint": plan["checkpoint"], "active": False}
        log("fencing_source")
        gate.persist(root, next_grant)
        log("source_fenced")
        gate.route(root, plan["target_id"])
        log("entry_switched")
        standby(plan, recovery, ingress=True)
        current(plan, deadline)
        gate.persist(root, {**next_grant, "active": True})
        gate.grant(root, plan["target_id"], next_grant["generation"])
        log("target_writer_enabled")
    return {"status": "takeover_ready", "site": plan["target_id"], "generation": next_grant["generation"],
            "recovery_batch": recovery["batch_id"], "checkpoint": plan["checkpoint"], "failures": failures}
