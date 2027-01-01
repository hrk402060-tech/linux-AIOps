"""Pinned offline projections only. No Kubernetes client, kubeconfig or workload payload."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from test_continuity import KEYS, Object, backup, plan, remaining, target, uid, when

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    from continuity import cluster, digest, encode, restore
finally:
    sys.path.remove(str(SCRIPTS))

NS = "restore-orders"
OBSERVE = SCRIPTS / "continuity_observe.py"


def obj(kind: str, name: str, number: int, namespace: str = "", **values: Any) -> Object:
    api = "apps/v1" if kind in {"Deployment", "StatefulSet"} else "v1"
    if kind in {"Backup", "BackupStorageLocation"}:
        api = "velero.io/v1"
    meta = {"name": name, "uid": uid(number), "deletionTimestamp": None}
    if namespace:
        meta["namespace"] = namespace
    return {"apiVersion": api, "kind": kind, "metadata": meta, **values}


def base(manifest: Object, pin: str, volumes: int) -> Object:
    media = manifest["backup"]
    imported = obj("Backup", media["name"], 10, "velero",
                   spec={"includedNamespaces": ["orders"], "storageLocation": media["storage"],
                         "snapshotVolumes": bool(volumes)},
                   status={"phase": "Completed", "warnings": 0, "errors": 0, "expiration": media["expires_at"],
                           "completionTimestamp": media["completed_at"], "volumeSnapshotsAttempted": volumes,
                           "volumeSnapshotsCompleted": volumes, "progress": {"itemsBackedUp": 7, "totalItems": 7}})
    store = obj("BackupStorageLocation", media["storage"], 11, "velero", spec={"accessMode": "ReadOnly"},
                status={"phase": "Available"})
    return {"manifest_sha256": pin, "checked_at": when(-15), "backup": imported, "storage": store,
            "namespaces": [obj("Namespace", name, num, status={"phase": "Active"})
                           for name, num in [("kube-system", 4), (NS, 9)]],
            "metadata": {"continue": "", "remainingItemCount": 0}, "restore": None, "items": []}


def resources(declaration: Object, kind: str, volumes: int) -> list[Object]:
    controller = obj(kind, "orders", 20, NS, spec={"replicas": 2})
    controller["metadata"]["generation"] = 3
    items = [controller, obj("Service", "internal", 21, NS, spec={"type": "ClusterIP"})]
    if volumes:
        items += [obj("PersistentVolumeClaim", "orders-data", 22, NS, spec={"volumeName": "pvc-alpha"},
                      status={"phase": "Bound"}),
                  obj("PersistentVolume", "pvc-alpha", 23, spec={
                      "claimRef": {"namespace": NS, "uid": uid(22), "name": "orders-data"},
                      "volume_id_sha256": "e" * 64}, status={"phase": "Bound"})]
    for item in items:
        item["metadata"]["labels"] = {"velero.io/backup-name": declaration["spec"]["backupName"],
                                      "velero.io/restore-name": declaration["metadata"]["name"]}
    return items


def projections(manifest: Object, pin: str, declaration: Object, kind: str, volumes: int) -> Object:
    before = base(manifest, pin, volumes)
    post = deepcopy(before)
    before["extras"] = {"orders": ["service/internal"]}
    before["source_volume_ids"] = {"orders": {"orders-data": "d" * 64} if volumes else {}}
    count = manifest["backup"]["restore_items"]
    task = deepcopy(declaration)
    task["metadata"].update(uid=uid(12), deletionTimestamp=None)
    task["status"] = {"phase": "Completed", "warnings": 0, "errors": 0, "startTimestamp": when(-14),
                      "completionTimestamp": when(-13), "progress": {"itemsRestored": count, "totalItems": count}}
    post.update(checked_at=when(-12), restore=task, items=resources(declaration, kind, volumes))
    media = {"manifest_sha256": pin, "source_uid": uid(3), "target_uid": uid(4), "restore_uid": uid(12),
             "checked_at": when(-10), "items": [{"namespace": NS, "namespace_uid": uid(9),
                                                 "pvc": "orders-data", "pvc_uid": uid(22), "pv_uid": uid(23),
                                                 "volume_id_sha256": "e" * 64, "content_sha256": "b" * 64}]
             if volumes else []}
    ready = deepcopy(post)
    status = {"observedGeneration": 3, "replicas": 2, "readyReplicas": 2, "availableReplicas": 2, "updatedReplicas": 2}
    if kind == "StatefulSet":
        status.update(currentReplicas=2, currentRevision="orders-1", updateRevision="orders-1")
    else:
        status.update(unavailableReplicas=0)
    ready["items"][0]["status"] = status
    ready["checked_at"] = when(-8)
    return {"before": before, "restored": post, "media": media, "ready": ready}


def sample(mode: str = "migration", kind: str = "Deployment", volumes: int = 1) -> Object:
    manifest = plan(mode)
    row = manifest["namespaces"][0]
    if not volumes:
        row["volumes"] = {}
    row["workloads"] = {kind.lower() + "/orders": 2}
    manifest["backup"]["restore_items"] = count = 2 + volumes * 2
    pin = digest(encode(manifest))
    records = [target(manifest, digest(encode(cluster(manifest, pin))) if mode == "rebuild" else None), backup(manifest)]
    records[1]["snapshot_count"] = volumes
    declaration = restore(manifest, pin, uid(4), records[1])
    records += remaining(digest(encode(declaration)))
    records[2].update(items=count, total=count)
    records[3]["bound"] = {NS: row["volumes"]}
    records[4]["ready"] = {NS: row["workloads"]}
    return {"manifest": manifest, "records": records, **projections(manifest, pin, declaration, kind, volumes)}


def run(root: Path, data: Object, steps: int = 7, reject: bool = False, *, bad: str = "") -> Object:
    def save(key: str, row: Object) -> list[str]:
        path = root / (key + ".json")
        raw = encode(row)
        path.write_bytes(raw)
        return [str(path), digest(raw) if key != bad else "f" * 64]

    path, pin = save("manifest", data["manifest"])
    args = [sys.executable, "-B", str(OBSERVE), "--manifest", path, "--manifest-sha256", pin]
    previous = pin
    for i, facts in enumerate(data["records"][:steps]):
        row = {"key": KEYS[i], "manifest_sha256": pin, "previous_sha256": previous,
               "checked_at": when([-18, -16, -11, -9, -7, -5, -3][i]),
               "source_uid": uid(3), "target_uid": uid(4), "facts": facts}
        path, previous = save(KEYS[i], row)
        args += ["--receipt", path, previous]
    for key in ["before", "restored", "media", "ready"][:steps - 1]:
        if key in data:
            args += ["--" + key, *save(key, data[key])]
    result = subprocess.run(args, capture_output=True, timeout=15)
    if reject:
        assert result.returncode == 1 and not result.stdout and result.stderr.startswith(b"Observation:"), result
        assert b"private-example" not in result.stderr and b"Traceback" not in result.stderr
        return {}
    assert result.returncode == (0 if steps == 7 else 3), result.stderr
    assert all(item not in result.stdout for item in (b"orders", b"internal", uid(4).encode(), b"private-example"))
    return json.loads(result.stdout)


@pytest.mark.parametrize("steps,mode,kind,volumes", [
    (3, "migration", "Deployment", 1), (4, "rebuild", "Deployment", 0), (5, "rebuild", "StatefulSet", 1),
    (6, "migration", "StatefulSet", 0), (7, "migration", "Deployment", 1),
])
def test_pinned_evidence_prefixes(tmp_path: Path, steps: int, mode: str, kind: str, volumes: int) -> None:
    data = sample(mode, kind, volumes)
    data["ready"]["items"].reverse()
    result = run(tmp_path, data, steps)
    assert result["observed_steps"] == KEYS[2:min(5, steps)]
    assert result["receipt_count"] == steps
    assert result["manifest_sha256"] == digest(encode(data["manifest"]))
    assert result["evidence_sha256"]["restored"] == digest(encode(data["restored"]))


@pytest.mark.parametrize("key", ["before", "restored", "media", "ready"])
def test_no_receipt_only_pass_or_unpinned_objects(tmp_path: Path, key: str) -> None:
    data = sample()
    run(tmp_path, data, reject=True, bad=key)
    del data[key]
    run(tmp_path, data, reject=True)


@pytest.mark.parametrize("path,value", [
    ("before.checked_at", when(-17)), ("before.items", [{}]), ("before.extras.orders", ["service/wrong"]),
    ("restored.metadata.continue", "more"), ("restored.metadata.remainingItemCount", False),
    ("restored.backup.metadata.uid", uid(44)), ("ready.storage.spec.accessMode", "ReadWrite"),
    ("ready.namespaces.0.metadata.uid", uid(55)), ("restored.namespaces.1.metadata.uid", uid(56)),
    ("ready.backup.status.progress.itemsBackedUp", 3), ("restored.restore.metadata.uid", uid(4)),
    ("restored.restore.spec.backupName", "other"), ("ready.restore.spec.existingResourcePolicy", "update"),
    ("ready.restore.spec.hooks", {}), ("ready.restore.status.phase", "PartiallyFailed"),
    ("restored.restore.status.progress.itemsRestored", 3), ("ready.restore.status.progress.totalItems", True),
    ("ready.restore.status.errors", False), ("restored.restore.status.warnings", 1),
    ("ready.items.0.metadata.uid", uid(74)), ("ready.items.1.spec.type", "ExternalName"),
    ("ready.items.0.metadata.deletionTimestamp", when(-9)), ("ready.items.0.metadata.labels", {}),
    ("ready.items.0.spec.replicas", 1), ("ready.items.0.status.observedGeneration", 2),
    ("ready.items.0.status.updatedReplicas", 1), ("ready.items.0.status.readyReplicas", 1),
    ("ready.items.0.status.availableReplicas", 1), ("ready.items.0.status.unavailableReplicas", False),
    ("restored.items.1.kind", "Secret"), ("ready.items.1.data", {"value": "private-example"}),
    ("restored.items.2.spec.volumeName", "other"), ("restored.items.3.status.phase", "Released"),
    ("restored.items.3.spec.claimRef.uid", uid(11)), ("media.items.0.namespace_uid", uid(4)),
    ("media.items.0.content_sha256", "f" * 64), ("media.items.0.pv_uid", uid(44)),
    ("media.items.0.volume_id_sha256", "a" * 64), ("before.source_volume_ids.orders.orders-data", "e" * 64),
    ("media.checked_at", when(-12)), ("ready.checked_at", when(-5)), ("ready.items", []),
    ("records.2.restore_uid", uid(55)), ("records.6.cutover_complete", False),
])
def test_mutated_pinned_data_is_rejected(tmp_path: Path, path: str, value: Any) -> None:
    data = sample()
    *prefix, last = path.split(".")
    node: Any = data
    for segment in prefix:
        node = node[int(segment)] if segment.isdecimal() else node[segment]
    node[last] = value
    run(tmp_path, data, reject=True)


def test_repeated_identity_incomplete_scope_and_stateful_revision(tmp_path: Path) -> None:
    data = sample()
    items = data["restored"]["items"]
    items.append(items[1])
    run(tmp_path, data, reject=True)
    items.pop()
    items[1] = items[0]
    run(tmp_path, data, reject=True)
    data = sample(kind="StatefulSet")
    data["ready"]["items"][0]["status"]["currentRevision"] = "orders-old"
    run(tmp_path, data, reject=True)


def test_velero_118_persisted_defaults_are_exact_not_wildcards(tmp_path: Path) -> None:
    data = sample()
    for key in ("restored", "ready"):
        spec = data[key]["restore"]["spec"]
        spec["itemOperationTimeout"] = "4h0m0s"
        spec["excludedResources"] += [
            "nodes", "backups.velero.io", "restores.velero.io", "resticrepositories.velero.io",
            "csinodes.storage.k8s.io", "volumeattachments.storage.k8s.io", "backuprepositories.velero.io",
        ]
    run(tmp_path, data)
    for key in ("restored", "ready"):
        data[key]["restore"]["spec"]["itemOperationTimeout"] = "12h0m0s"
    run(tmp_path, data, reject=True)
    for key in ("restored", "ready"):
        spec = data[key]["restore"]["spec"]
        spec["itemOperationTimeout"] = "4h0m0s"
        spec["excludedResources"][-1] = "deployments.apps"
    run(tmp_path, data, reject=True)
