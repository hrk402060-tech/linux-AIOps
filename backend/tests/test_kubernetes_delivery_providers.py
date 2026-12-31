from datetime import datetime, timedelta, timezone

import pytest

from src.services import kubernetes_delivery_velero as velero
from src.services import kubernetes_delivery_flux as flux
from src.services.kubernetes_delivery_types import Blocked, MARKER, Object

URL = "https://192.0.2.10:6443"
BASE = dict(id="night", label="运维计划", cluster_id="cluster", cluster_endpoint=URL, endpoint=URL,
            namespace="velero", identity="delivery")
TASK = "10000000-0000-4000-8000-000000000035"
UID = "10000000-0000-4000-8000-000000000036"
HASH = "sha256:" + "a" * 64


class Provider:
    def __init__(self) -> None:
        self.records: dict[str, Object] = {}
        self.sent: list[str] = []

    def get(self, path: str) -> Object | None:
        return self.records.get(path)

    def create(self, path: str, body: Object) -> Object:
        metadata = body["metadata"]
        assert isinstance(metadata, dict)
        key = f"{path}/{metadata['name']}"
        assert key not in self.records
        self.sent.append(key)
        metadata.update(uid=UID, generation=1)
        self.records[key] = body
        return body

    def patch(self, path: str, body: list[Object]) -> Object:
        raise AssertionError


def backup() -> tuple[Provider, velero.BackupPlan, Object]:
    client = Provider()
    client.records["/apis/velero.io/v1/namespaces/velero/backupstoragelocations/primary"] = {
        "status": {"phase": "Available"}, "metadata": {"uid": UID},
    }
    client.records["/api/v1/namespaces/orders"] = {"metadata": {"uid": UID}, "status": {"phase": "Active"}}
    client.records["/api/v1/namespaces/orders/persistentvolumeclaims?limit=257"] = {
        "items": [{"metadata": {"name": "disk"}, "status": {"phase": "Bound"}}]}
    plan = velero.BackupPlan(**BASE, action="backup", source="orders", source_uid=UID, storage="primary",
                             storage_uid=UID, expected_volumes=1)
    assert velero.run(plan, client, TASK, check=False).status == "running"
    record = client.records[client.sent[0]]
    record["status"] = {"phase": "Completed", "volumeSnapshotsAttempted": 1, "volumeSnapshotsCompleted": 1,
                        "expiration": (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat(),
                        "completionTimestamp": datetime.now(timezone.utc).isoformat(),
                        "progress": {"itemsBackedUp": 12, "totalItems": 12}}
    return client, plan, record


def test_volume_coverage_and_no_replay() -> None:
    client, plan, row = backup()
    assert velero.run(plan, client, TASK, check=True).status == "succeeded"
    assert len(client.sent) == 1
    row["status"]["volumeSnapshotsCompleted"] = 0
    assert velero.run(plan, client, TASK, check=True).status != "succeeded"
    row["metadata"]["annotations"][MARKER] = "other"
    assert velero.run(plan, client, TASK, check=True).status == "unknown"


def test_restore_rejects_replaced_source_or_existing_target() -> None:
    client, _, row = backup()
    plan = velero.RestorePlan(**BASE, action="restore", source="orders", storage="primary",
                              storage_uid=UID, backup=row["metadata"]["name"], backup_uid=UID,
                              target="restore-orders", expected_volumes=1)
    client.records["/api/v1/namespaces/restore-orders"] = {"metadata": {"uid": UID}}
    with pytest.raises(Blocked):
        velero.run(plan, client, UID, check=False)
    del client.records["/api/v1/namespaces/restore-orders"]
    row["metadata"]["uid"] = TASK
    with pytest.raises(Blocked):
        velero.run(plan, client, UID, check=False)
    row["metadata"]["uid"] = UID
    assert velero.run(plan, client, UID, check=False).status == "running"
    assert len(client.sent) == 2
    restored = client.records[client.sent[-1]]
    assert restored["spec"]["namespaceMapping"] == {"orders": "restore-orders"}
    assert velero.run(plan, client, UID, check=True).status == "running"
    restored["status"] = {"phase": "Completed", "completionTimestamp": datetime.now(timezone.utc).isoformat(),
                          "progress": {"itemsRestored": 2, "totalItems": 2}}
    client.records["/api/v1/namespaces/restore-orders"] = {"status": {"phase": "Active"}}
    pvc = {"status": {"phase": "Pending"}, "metadata": {"name": "disk", "labels": {
        "velero.io/backup-name": plan.backup, "velero.io/restore-name": "ops-" + UID}}}
    client.records["/api/v1/namespaces/restore-orders/persistentvolumeclaims?limit=257"] = {"items": [pvc]}
    assert velero.run(plan, client, UID, check=True).status == "unknown"
    pvc["status"]["phase"] = "Bound"
    assert velero.run(plan, client, UID, check=True).status == "succeeded"
    row["metadata"]["uid"] = TASK
    assert velero.run(plan, client, UID, check=True).status == "unknown"
    assert len(client.sent) == 2


def test_flux_pinned_source_and_real_release_status() -> None:
    client = Provider()
    plan = flux.HelmPlan(**{**BASE, "namespace": "orders"}, action="helm", release="orders-web",
                         repository="stable", repository_uid=UID, chart_digest=HASH, chart_version="1.2.3")
    repo: Object = {"metadata": {"uid": UID, "generation": 4, "name": "stable", "namespace": "orders"},
                    "spec": {"ref": {"digest": HASH}},
                    "status": {"observedGeneration": 4, "artifact": {"revision": "1.2.3@" + HASH},
                               "conditions": [{"type": "Ready", "status": "True"}]}}
    client.records["/apis/source.toolkit.fluxcd.io/v1/namespaces/orders/ocirepositories/stable"] = repo
    repo["spec"]["ref"]["digest"] = "sha256:" + "b" * 64
    with pytest.raises(Blocked):
        flux.run(plan, client, TASK, check=False)
    assert not client.sent
    repo["spec"]["ref"]["digest"] = HASH
    assert flux.run(plan, client, TASK, check=False).status == "running"
    record = client.records[client.sent[0]]
    record["status"] = {"observedGeneration": 1, "conditions": [{"type": "Ready", "status": "True"}],
                        "history": [{"status": "deployed", "chartVersion": "1.2.3", "version": 1,
                                     "name": "orders-web", "namespace": "orders"}],
                        "lastAttemptedRevisionDigest": HASH}
    assert flux.run(plan, client, TASK, check=True).status == "succeeded"
    record["status"]["observedGeneration"] = 0
    assert flux.run(plan, client, TASK, check=True).status != "succeeded"
    record["status"]["observedGeneration"] = 1
    record["spec"]["chartRef"]["namespace"] = "another"
    assert flux.run(plan, client, TASK, check=True).status == "unknown"
    assert len(client.sent) == 1
