"""Cross-check pinned local, redacted Kubernetes observations against continuity receipts."""
import argparse
import json
from pathlib import Path
import sys

from continuity import match, restore, verify
from continuity_contract import STEPS, Object, fields, load, require, timestamp, volume_count
from continuity_observe_objects import check_bindings, check_media, compare_ready, expected_scope, inventory

SOURCES = ("before", "restored", "media", "ready")


def reserved(plan: Object, rows: list[Object]) -> set[str]:
    identifiers = [plan["source_uid"], rows[0]["target_uid"], plan["batch_id"], plan["cluster_id"],
                   plan["backup"]["uid"], plan["backup"]["storage_uid"], rows[1]["facts"]["import_uid"],
                   rows[1]["facts"]["target_storage_uid"], rows[2]["facts"]["restore_uid"],
                   *rows[0]["facts"]["target_namespaces"].values(), *rows[1]["facts"]["source_namespaces"].values()]
    if plan["topology"]:
        identifiers.append(plan["topology"]["class_uid"])
    require(len(set(identifiers)) == len(identifiers), "overlapping identities")
    return set(identifiers)


def check_origins(plan: Object, rows: list[Object], snapshot: Object) -> None:
    spaces = {"kube-system": rows[0]["target_uid"], **rows[0]["facts"]["target_namespaces"]}
    require(isinstance(snapshot["namespaces"], list) and len(snapshot["namespaces"]) == len(spaces),
            "unexpected target namespace count")
    for row in snapshot["namespaces"]:
        name = row["metadata"]["name"]
        match(row, {"kind": "Namespace", "apiVersion": "v1", "status": {"phase": "Active"},
                    "metadata": {"name": name, "uid": spaces.pop(name), "deletionTimestamp": None}}, "namespace")
    backup = plan["backup"]
    imported = rows[1]["facts"]
    metadata = {"namespace": plan["velero_namespace"], "deletionTimestamp": None}
    match(snapshot["storage"], {
        "apiVersion": "velero.io/v1", "kind": "BackupStorageLocation",
        "metadata": {**metadata, "name": backup["storage"], "uid": imported["target_storage_uid"]},
        "spec": {"accessMode": "ReadOnly"}, "status": {"phase": "Available"},
    }, "backup storage")
    volumes = volume_count(plan)
    match(snapshot["backup"], {
        "apiVersion": "velero.io/v1", "kind": "Backup",
        "metadata": {**metadata, "name": backup["name"], "uid": imported["import_uid"]},
        "spec": {"storageLocation": backup["storage"], "includedNamespaces": [n["source"] for n in plan["namespaces"]],
                 "snapshotVolumes": volumes > 0},
        "status": {"phase": "Completed", "warnings": 0, "errors": 0, "completionTimestamp": backup["completed_at"],
                   "expiration": backup["expires_at"], "volumeSnapshotsAttempted": volumes,
                   "volumeSnapshotsCompleted": volumes,
                   "progress": {"itemsBackedUp": backup["items"], "totalItems": backup["items"]}},
    }, "backup")


def check_snapshot(plan: Object, pin: str, rows: list[Object], snapshot: Object, stage: str) -> None:
    shape = "manifest_sha256 checked_at namespaces backup storage restore metadata items"
    fields(snapshot, shape + (" extras source_volume_ids" if stage == "before" else ""))
    require(snapshot["manifest_sha256"] == pin, "manifest mismatch")
    match(snapshot["metadata"], {"continue": "", "remainingItemCount": 0}, "incomplete inventory")
    lower, upper = (3, 4) if stage == "ready" else (1, 2)
    require(timestamp(rows[lower]["checked_at"]) <= timestamp(snapshot["checked_at"]) <=
            timestamp(rows[upper]["checked_at"]), "observation outside receipt window")
    check_origins(plan, rows, snapshot)
    if stage == "before":
        require(snapshot["restore"] is None and snapshot["items"] == [], "target not empty")


def check_restore(plan: Object, pin: str, rows: list[Object], before: Object, post: Object) -> None:
    declaration = restore(plan, pin, rows[0]["target_uid"], rows[1]["facts"])
    state = post["restore"]["status"]
    start, end = state["startTimestamp"], state["completionTimestamp"]
    require(timestamp(before["checked_at"]) <= timestamp(start) <= timestamp(end) <= timestamp(post["checked_at"]),
            "out-of-order restore")
    count = plan["backup"]["restore_items"]
    declaration["metadata"].update(uid=rows[2]["facts"]["restore_uid"], deletionTimestamp=None)
    # v1.18 persists these internal exclusions and its operation timeout after admission.
    if "itemOperationTimeout" in post["restore"]["spec"]:
        declaration["spec"]["itemOperationTimeout"] = "4h0m0s"
        declaration["spec"]["excludedResources"].extend([
            "nodes", "backups.velero.io", "restores.velero.io", "resticrepositories.velero.io",
            "csinodes.storage.k8s.io", "volumeattachments.storage.k8s.io", "backuprepositories.velero.io",
        ])
    declaration["status"] = {"phase": "Completed", "startTimestamp": start, "completionTimestamp": end,
                             "warnings": 0, "errors": 0, "progress": {"itemsRestored": count, "totalItems": count}}
    match(post["restore"], declaration, "restore")


def observe(plan: Object, pin: str, rows: list[Object], documents: Object) -> None:
    require(3 <= len(rows) <= len(STEPS) and set(documents) == set(SOURCES[:len(rows) - 1]),
            "unexpected observation or receipt count")
    before, post = documents["before"], documents["restored"]
    check_snapshot(plan, pin, rows, before, "before")
    check_snapshot(plan, pin, rows, post, "restored")
    check_restore(plan, pin, rows, before, post)
    scope, source_ids = expected_scope(plan, before)
    restored = inventory(plan, post, reserved(plan, rows), scope, ready=False)
    readings = check_bindings(plan, rows, restored, source_ids)
    if len(rows) >= 4:
        check_media(documents["media"], pin, rows, readings)
    if len(rows) >= 5:
        final = documents["ready"]
        check_snapshot(plan, pin, rows, final, "ready")
        match(final["restore"], post["restore"], "restore changed")
        compare_ready(restored, inventory(plan, final, reserved(plan, rows), scope, ready=True))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--receipt", nargs=2, action="append", default=[], metavar=("FILE", "SHA256"))
    for key in SOURCES:
        parser.add_argument("--" + key, nargs=2, action="append", metavar=("FILE", "SHA256"))
    args = parser.parse_args()
    stage = "manifest"
    try:
        pin = args.manifest_sha256
        plan = load(args.manifest, pin)
        stage = "receipts"
        rows = verify(plan, pin, args.receipt)
        stage = "evidence"
        documents, pins = {}, {}
        for key in SOURCES:
            if values := getattr(args, key):
                require(len(values) == 1, "duplicate observation argument")
                path, sha = values[0]
                documents[key] = load(Path(path), sha)
                pins[key] = sha
        stage = "comparison"
        observe(plan, pin, rows, documents)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError, IndexError) as exc:
        print(f"Observation: rejected {stage} ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(json.dumps({"manifest_sha256": pin, "receipt_count": len(rows),
                      "last_receipt_sha256": args.receipt[-1][1], "evidence_sha256": pins,
                      "observed_steps": [row["key"] for row in rows[2:5]]}, sort_keys=True))
    return 0 if len(rows) == len(STEPS) else 3


if __name__ == "__main__":
    sys.exit(main())
