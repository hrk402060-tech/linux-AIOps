from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.services import kubernetes_delivery_velero as velero
from src.services.kubernetes_delivery import _PLANS
from src.services.kubernetes_delivery_types import Blocked, Object
from test_kubernetes_delivery_providers import BASE, TASK, UID, Provider


def _pvc(count: int, *, restored: bool = False) -> Object:
    labels = {"velero.io/backup-name": "ops-" + TASK, "velero.io/restore-name": "ops-" + UID} if restored else {}
    return {"items": [{"metadata": {"name": f"disk-{n}", "labels": labels},
                       "status": {"phase": "Bound"}} for n in range(count)]}


def _provider() -> Provider:
    client = Provider()
    client.records["/apis/velero.io/v1/namespaces/velero/backupstoragelocations/primary"] = {
        "metadata": {"uid": UID}, "status": {"phase": "Available"}}
    for name, uid, count in [("orders", UID, 1), ("payments", TASK, 0)]:
        client.records[f"/api/v1/namespaces/{name}"] = {
            "metadata": {"uid": uid}, "status": {"phase": "Active"}}
        client.records[f"/api/v1/namespaces/{name}/persistentvolumeclaims?limit=257"] = _pvc(count)
    return client


def _backup() -> Object:
    return {**BASE, "action": "backup", "storage": "primary", "storage_uid": UID, "expected_volumes": 1,
            "namespaces": [{"source": "orders", "source_uid": UID, "volumes": 1},
                           {"source": "payments", "source_uid": TASK, "volumes": 0}]}


def _restore() -> Object:
    return {**BASE, "action": "restore", "storage": "primary", "storage_uid": UID,
            "backup": "ops-" + TASK, "backup_uid": UID, "expected_volumes": 1,
            "namespaces": [{"source": "orders", "target": "restore-orders", "volumes": 1},
                           {"source": "payments", "target": "restore-payments", "volumes": 0}]}


def _completed(client: Provider) -> Object:
    plan = velero.BackupPlan.model_validate(_backup())
    assert velero.run(plan, client, TASK, check=False).status == "running"
    backup = client.records[client.sent[0]]
    now = datetime.now(timezone.utc)
    backup["status"] = {"phase": "Completed", "completionTimestamp": now.isoformat(),
                        "expiration": (now + timedelta(hours=1)).isoformat(),
                        "progress": {"totalItems": 3, "itemsBackedUp": 3},
                        "volumeSnapshotsAttempted": 1, "volumeSnapshotsCompleted": 1}
    assert velero.run(plan, client, TASK, check=True).status == "succeeded"
    return backup


def test_multi_namespace_backup_and_restore_one_task_each() -> None:
    client = _provider()
    source = _completed(client)
    assert source["spec"]["includedNamespaces"] == ["orders", "payments"]
    assert "includeClusterResources" not in source["spec"]
    plan = velero.RestorePlan.model_validate(_restore())
    for value in ("restore-orders", "restore-payments"):
        assert value in plan.summary()
    assert velero.run(plan, client, UID, check=False).status == "running"
    restored = client.records[client.sent[-1]]
    assert "includeClusterResources" not in restored["spec"]
    assert restored["spec"]["namespaceMapping"] == {"orders": "restore-orders", "payments": "restore-payments"}
    restored["status"] = {"phase": "Completed", "completionTimestamp": datetime.now(timezone.utc).isoformat(),
                          "progress": {"itemsRestored": 3, "totalItems": 3}}
    for name, count in [("restore-orders", 1), ("restore-payments", 0)]:
        path = f"/api/v1/namespaces/{name}"
        client.records[path] = {"status": {"phase": "Active"}}
        client.records[path + "/persistentvolumeclaims?limit=257"] = _pvc(count, restored=True)
    assert velero.run(plan, client, UID, check=True).status == "succeeded"
    client.records["/api/v1/namespaces/restore-orders/persistentvolumeclaims?limit=257"] = _pvc(1)
    assert velero.run(plan, client, UID, check=True).status == "unknown"
    client.records["/api/v1/namespaces/restore-payments/persistentvolumeclaims?limit=257"] = _pvc(1, restored=True)
    client.records["/api/v1/namespaces/restore-orders/persistentvolumeclaims?limit=257"] = _pvc(0)
    assert velero.run(plan, client, UID, check=True).status == "unknown"
    assert len(client.sent) == 2


@pytest.mark.parametrize("case", ["mixed", "reserved", "duplicate", "invalid-total", "uid", "wildcard"])
def test_reject_ambiguous_namespace_set(case: str) -> None:
    body = _backup()
    if case == "mixed":
        body.update(source="other", source_uid=UID)
    elif case == "invalid-total":
        body.update(expected_volumes=2)
    elif case == "uid":
        body["namespaces"][1]["source_uid"] = UID
    else:
        body["namespaces"][1]["source"] = {"reserved": "kube-system", "duplicate": "orders", "wildcard": "*"}[case]
    with pytest.raises(ValidationError):
        velero.BackupPlan.model_validate(body)


@pytest.mark.parametrize("target", ["restore-orders", "orders", "kube-default", "default"])
def test_unsafe_restore_mapping(target: str) -> None:
    body = _restore()
    body["namespaces"][1]["target"] = target
    with pytest.raises(ValidationError):
        velero.RestorePlan.model_validate(body)


@pytest.mark.parametrize("case", ["missing", "replaced", "deleting", "volumes", "truncated"])
def test_no_partial_write_if_second_namespace_invalid(case: str) -> None:
    client = _provider()
    plan = velero.BackupPlan.model_validate(_backup())
    path = "/api/v1/namespaces/payments"
    if case == "missing":
        del client.records[path]
    elif case == "replaced":
        client.records[path]["metadata"] = {"uid": UID}
    elif case == "deleting":
        client.records[path]["metadata"] = {"uid": TASK, "deletionTimestamp": "today"}
    elif case == "volumes":
        client.records[path + "/persistentvolumeclaims?limit=257"] = _pvc(1)
    else:
        client.records[path + "/persistentvolumeclaims?limit=257"]["metadata"] = {"continue": "next"}
    with pytest.raises(Blocked):
        velero.run(plan, client, TASK, check=False)
    assert not client.sent


@pytest.mark.parametrize("case", ["conflict", "filtered", "excluded", "incomplete", "missing-exclusion"])
def test_restore_rejects_incomplete_or_occupied_plan(case: str) -> None:
    client = _provider()
    backup = _completed(client)
    plan = velero.RestorePlan.model_validate(_restore())
    if case == "conflict":
        client.records["/api/v1/namespaces/restore-payments"] = {}
    elif case == "filtered":
        backup["spec"]["labelSelector"] = {"matchLabels": {"unrelated": "yes"}}
    elif case == "excluded":
        backup["spec"]["excludedNamespaces"] = ["payments"]
    elif case == "incomplete":
        backup["spec"]["includedNamespaces"] = ["orders"]
    else:
        backup["spec"]["excludedResources"] = []
    with pytest.raises(Blocked):
        velero.run(plan, client, UID, check=False)
    assert len(client.sent) == 1


def test_existing_plan_keeps_approved_serialization() -> None:
    backup = {**BASE, "action": "backup", "storage": "primary", "storage_uid": UID, "source_uid": UID,
              "expected_volumes": 1, "source": "orders", "ttl_hours": 720}
    restore = {**BASE, "action": "restore", "storage": "primary", "storage_uid": UID, "backup": "orders-a",
               "backup_uid": UID, "expected_volumes": 1, "source": "orders", "target": "restore-orders"}
    assert velero.BackupPlan.model_validate(backup).model_dump() == backup
    assert velero.RestorePlan.model_validate(restore).model_dump() == restore


@pytest.mark.parametrize("bad", [{"volumeSnapshotsCompleted": True}, {"csiVolumeSnapshotsAttempted": 1},
                                 {"progress": {"itemsBackedUp": True, "totalItems": 1}},
                                 {"volumeSnapshotsAttempted": None}, {"warnings": 1}])
def test_no_success_on_partial_or_invalid_snapshot_receipt(bad: Object) -> None:
    client = _provider()
    row = _completed(client)
    row["status"].update(bad)
    result = velero.run(velero.BackupPlan.model_validate(_backup()), client, TASK, check=True)
    assert result.status == "unknown"
    assert len(client.sent) == 1


def test_zero_volume_policy_is_explicit() -> None:
    client = _provider()
    args = _backup()
    args["expected_volumes"] = 0
    args["namespaces"][0]["volumes"] = 0
    plan = velero.BackupPlan.model_validate(args)
    with pytest.raises(Blocked):
        velero.run(plan, client, TASK, check=False)
    client.records["/api/v1/namespaces/orders/persistentvolumeclaims?limit=257"] = _pvc(0)
    assert velero.run(plan, client, TASK, check=False).status == "running"
    spec = client.records[client.sent[0]]["spec"]
    assert spec["includeClusterResources"] is False and spec["snapshotVolumes"] is False


@pytest.mark.parametrize("path", [
    "/apis/velero.io/v1/namespaces/velero/backupstoragelocations/primary",
    "/api/v1/namespaces/payments",
])
def test_recheck_bound_storage_and_sources_before_success(path: str) -> None:
    client = _provider()
    _completed(client)
    client.records[path]["metadata"] = {"uid": "changed"}
    outcome = velero.run(velero.BackupPlan.model_validate(_backup()), client, TASK, check=True)
    assert outcome.status == "unknown" and len(client.sent) == 1


def test_published_multi_namespace_plans_load_with_application_schema() -> None:
    examples = Path(__file__).resolve().parents[2] / "docs" / "cluster-operations-batch.example.json"
    plans = _PLANS.validate_json(examples.read_bytes())
    assert [p.action for p in plans] == ["backup", "restore"]
    assert len(plans[0].entries) == len(plans[1].entries) == 2
    assert {item.source: item.volumes for item in plans[0].entries} == {
        item.source: item.volumes for item in plans[1].entries}
