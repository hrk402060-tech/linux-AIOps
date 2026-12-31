"""Generate offline declarations or verify a chain of independently pinned field receipts."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

from continuity_contract import (
    STEPS, Object, digest, encode, fields, identifier, load, pattern, require, timestamp, validate, volume_count,
)


def cluster(plan: Object, pin: str) -> Object:
    topology = plan["topology"]
    return {
        "apiVersion": "cluster.x-k8s.io/v1beta2", "kind": "Cluster",
        "metadata": {"name": topology["name"], "namespace": topology["namespace"], "annotations": {
            "continuity.workposition.io/manifest": pin,
            "continuity.workposition.io/class-uid": topology["class_uid"],
            "continuity.workposition.io/source-uid": plan["source_uid"],
        }},
        "spec": {"topology": {
            "classRef": {"name": topology["class_name"], "namespace": topology["namespace"]},
            "version": plan["version"], "controlPlane": {"replicas": plan["control_plane"]},
            "workers": {"machineDeployments": [{"name": "primary", "class": topology["worker_class"],
                                               "replicas": plan["workers"]}]},
        }},
    }


def restore(plan: Object, pin: str, target: str, imported: Object) -> Object:
    volumes = volume_count(plan) > 0
    resources = ["deployments.apps", "statefulsets.apps", "services", "configmaps"]
    if volumes:
        resources.extend(["persistentvolumeclaims", "persistentvolumes"])
    spaces = plan["namespaces"]
    return {
        "apiVersion": "velero.io/v1", "kind": "Restore",
        "metadata": {"name": "transfer-" + plan["batch_id"], "namespace": plan["velero_namespace"],
                     "annotations": {
                         "continuity.workposition.io/manifest": pin,
                         "continuity.workposition.io/source-uid": plan["source_uid"],
                         "continuity.workposition.io/target-uid": target,
                         "continuity.workposition.io/backup-uid": imported["import_uid"],
                         "continuity.workposition.io/storage-uid": imported["target_storage_uid"],
                     }},
        "spec": {"backupName": plan["backup"]["name"], "includedNamespaces": [n["source"] for n in spaces],
                 "namespaceMapping": {n["source"]: n["target"] for n in spaces},
                 "includedResources": resources,
                 "excludedResources": ["secrets", "serviceaccounts", "roles.rbac.authorization.k8s.io",
                                       "rolebindings.rbac.authorization.k8s.io", "clusterroles.rbac.authorization.k8s.io",
                                       "clusterrolebindings.rbac.authorization.k8s.io", "events", "events.events.k8s.io"],
                 "includeClusterResources": volumes, "restorePVs": volumes, "existingResourcePolicy": "none"},
    }


def match(record: Object, expected: Object, key: str) -> None:
    # JSON comparison distinguishes true/1 and false/0, including nested evidence.
    require(encode(record) == encode(expected), f"{key} evidence incomplete or conflicting")


def validate_target(plan: Object, pin: str, facts: Object, target: str) -> None:
    ids = facts.get("target_namespaces")
    require(isinstance(ids, dict) and set(ids) == {v["target"] for v in plan["namespaces"]},
            "target namespaces do not match")
    originals = {v["source_uid"] for v in plan["namespaces"]} | {plan["source_uid"], target}
    observed = {identifier(value) for value in ids.values()}
    require(len(observed) == len(ids) and not observed & originals, "non-independent namespaces")
    rebuilt = plan["mode"] == "rebuild"
    match(facts, {
        "version": plan["version"], "control_plane_ready": plan["control_plane"], "workers_ready": plan["workers"],
        "etcd_healthy": plan["control_plane"], "api_ready": True, "isolated": True, "targets_empty": True,
        "no_conflicts": True, "target_namespaces": ids,
        "class_uid": plan["topology"]["class_uid"] if rebuilt else None,
        "cluster_sha256": digest(encode(cluster(plan, pin))) if rebuilt else None,
    }, "target")


def validate_backup(plan: Object, facts: Object) -> None:
    backup = plan["backup"]
    imported = identifier(facts["import_uid"])
    storage = identifier(facts["target_storage_uid"])
    require(len({imported, storage, backup["uid"], backup["storage_uid"]}) == 4, "source identity reused")
    match(facts, {
        "backup": backup, "archive_sha256": backup["archive_sha256"], "phase": "Completed",
        "import_uid": imported, "target_storage_uid": storage, "read_only": True, "consistent": True,
        "available": True, "snapshot_count": volume_count(plan), "volumes_portable": True,
        "source_namespaces": {item["source"]: item["source_uid"] for item in plan["namespaces"]},
        "warnings": 0, "errors": 0, "hooks": 0, "identity_resources": 0, "unapproved_resources": 0,
    }, "backup")


def validate_read_write(plan: Object, facts: Object) -> None:
    checks = {}
    for row in plan["namespaces"]:
        value = facts["checks"][row["target"]]["written_sha256"]
        pattern(value, r"[a-f0-9]{64}")
        require(value != row["read_sha256"], "write probe indistinguishable from source read")
        checks[row["target"]] = {"read_sha256": row["read_sha256"], "written_sha256": value,
                                 "read_back_sha256": value, "cleaned": True}
    match(facts, {"checks": checks}, "read_write")


def validate_facts(plan: Object, pin: str, rows: list[Object]) -> None:
    record = rows[-1]
    key, facts = record["key"], record["facts"]
    if key == "target":
        validate_target(plan, pin, facts, record["target_uid"])
    elif key == "backup":
        validate_backup(plan, facts)
    elif key == "restore":
        imported = rows[1]["facts"]
        count = plan["backup"]["restore_items"]
        declaration = restore(plan, pin, record["target_uid"], imported)
        match(facts, {
            "restore_uid": identifier(facts["restore_uid"]), "restore_sha256": digest(encode(declaration)),
            "import_uid": imported["import_uid"], "target_storage_uid": imported["target_storage_uid"],
            "phase": "Completed", "items": count, "total": count, "warnings": 0, "errors": 0,
            "skipped": 0, "overwritten": 0, "source_preserved": True,
        }, key)
    elif key == "volumes":
        match(facts, {"restore_uid": rows[2]["facts"]["restore_uid"], "independent_storage": True,
                      "bound": {item["target"]: item["volumes"] for item in plan["namespaces"]}}, key)
    elif key == "workloads":
        match(facts, {"restore_uid": rows[2]["facts"]["restore_uid"], "all_available": True,
                      "ready": {item["target"]: item["workloads"] for item in plan["namespaces"]}}, key)
    elif key == "read_write":
        validate_read_write(plan, facts)
    else:
        match(facts, {"ticket_id": identifier(facts["ticket_id"]), "approved": True, "cutover_complete": True,
                      "source_preserved": True, "rollback_ready": True, "single_writer": True,
                      "reconciled": True, "business_accepted": True}, key)


def verify(plan: Object, pin: str, receipts: list[list[str]]) -> list[Object]:
    validate(plan)
    require(len(receipts) <= len(STEPS), "unexpected receipt count")
    rows: list[Object] = []
    previous = pin
    checked = timestamp(plan["approved_at"])
    target = plan["target_uid"]
    for i, (path, sha) in enumerate(receipts):
        entry = load(Path(path), sha)
        fields(entry, "key manifest_sha256 previous_sha256 checked_at source_uid target_uid facts")
        require(entry["key"] == STEPS[i][0] and entry["manifest_sha256"] == pin
                and entry["previous_sha256"] == previous, "unexpected receipt order or batch")
        target = target or identifier(entry["target_uid"])
        require(entry["source_uid"] == plan["source_uid"] != target == entry["target_uid"],
                "source or target drift")
        moment = timestamp(entry["checked_at"])
        require(checked <= moment <= datetime.now(timezone.utc), "invalid receipt time")
        require(isinstance(entry["facts"], dict), "invalid facts")
        rows.append(entry)
        validate_facts(plan, pin, rows)
        previous, checked = sha, moment
    return rows


def publish(plan: Object, pin: str, rows: list[Object], out: Path) -> int:
    steps = []
    for i, (key, label, detail) in enumerate(STEPS):
        complete = i < len(rows)
        if key == "volumes" and not volume_count(plan):
            detail = "清册无持久卷，目标核对为零卷"
        steps.append({"key": key, "label": label, "status": "verified" if complete else "pending",
                      "detail": detail if complete else "待独立核验",
                      "checked_at": rows[i]["checked_at"] if complete else None})
    done = len(rows) == len(STEPS)
    report = {"mode": plan["mode"], "cluster_id": plan["cluster_id"],
              "cluster_revision": plan["cluster_revision"], "manifest_sha256": pin,
              "status": "verified" if done else "partial", "steps": steps,
              "completed_at": rows[-1]["checked_at"] if done else None}
    docs = {}
    if not rows and plan["mode"] == "rebuild":
        docs["cluster.json"] = cluster(plan, pin)
    elif len(rows) == 2:
        docs["restore.json"] = restore(plan, pin, rows[0]["target_uid"], rows[1]["facts"])
    docs["report.json"] = report
    out.mkdir(mode=0o700)
    hashes = {}
    for name, value in docs.items():
        data = encode(value)
        with (out / name).open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        hashes[name.removesuffix(".json") + "_sha256"] = digest(data)
    print(json.dumps({"status": report["status"], **hashes}))
    return 0 if done else 3


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--receipt", nargs=2, action="append", default=[], metavar=("FILE", "SHA256"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        plan = load(args.manifest, args.manifest_sha256)
        rows = verify(plan, args.manifest_sha256, args.receipt)
        return publish(plan, args.manifest_sha256, rows, args.output)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError) as exc:
        print("Continuity: rejected input or output:", type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
