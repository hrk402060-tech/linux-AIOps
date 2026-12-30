import json
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from src.config import Settings
from src.models.kubernetes_cluster import KubernetesCluster
from src.services import kubernetes_delivery as delivery
from src.services.kubernetes_delivery_types import ActionPlan
from src.services.kubernetes_delivery_client import DeliveryClient, Uncertain

ENDPOINT = "https://192.0.2.20:6443"
BASE = dict(id="backup-a", label="业务备份", action="backup", cluster_id="demo",
            cluster_endpoint=ENDPOINT, endpoint=ENDPOINT, identity="backup", namespace="velero")


def test_no_profile_and_binding_rejected(tmp_path: Path) -> None:
    setting = Settings(_env_file=None, kubernetes_delivery_root="")
    cluster = KubernetesCluster(id="demo", endpoint=ENDPOINT, revision=1)
    assert delivery.profiles(setting, cluster) == []
    assert delivery.execute(setting, cluster, "backup-a", "1" * 64, "op").status == "failed"
    assert delivery.reconcile(setting, cluster, "backup-a", "1" * 64, "op").status == "unknown"
    setting.kubernetes_delivery_root = str(tmp_path)
    (tmp_path / "plans.json").write_text("[]", encoding="utf-8")
    assert delivery.profiles(setting, cluster) == []


@pytest.mark.parametrize("patch", [
    {"identity": "../default"}, {"namespace": "ns/other"}, {"extra": "command"},
    {"cluster_endpoint": "http://localhost:8080"}, {"endpoint": ENDPOINT + "/api"},
])
def test_forbid_noncanonical_plan(patch: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        ActionPlan.model_validate({**BASE, **patch})


def setup_plan(root: Path) -> tuple[Settings, KubernetesCluster]:
    settings = Settings(_env_file=None, kubernetes_delivery_root=str(root),
                        kubernetes_api_allowed_cidrs="192.0.2.0/24")
    item = {**BASE, "source": "orders", "source_uid": str(uuid4()), "storage": "primary",
            "storage_uid": str(uuid4()), "expected_volumes": 0}
    (root / "plans.json").write_text(json.dumps([item]), encoding="utf-8")
    (root / "backup").mkdir()
    for name in ["token", "ca.crt"]:
        (root / "backup" / name).write_bytes(b"local-only")
    return settings, KubernetesCluster(id="demo", endpoint=ENDPOINT, revision=1)


@pytest.mark.parametrize("change", ["scope", "policy", "certificate", "plan", "missing", "id"])
def test_change_since_review_blocks_submission(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str) -> None:
    settings, cluster = setup_plan(tmp_path)
    original, = delivery.profiles(settings, cluster)
    assert original.available and original.digest and len(original.digest) == 64
    monkeypatch.setattr(delivery, "DeliveryClient", lambda *a, **kw: pytest.fail("Unexpected remote call"))
    if change == "scope":
        cluster.endpoint = "https://192.0.2.45:6443"
    elif change == "id":
        cluster.id = "other"
    elif change == "policy":
        settings.kubernetes_api_denied_cidrs = "192.0.2.0/24"
    elif change == "certificate":
        (tmp_path / "backup" / "ca.crt").write_bytes(b"changed")
    elif change == "plan":
        file = tmp_path / "plans.json"
        file.write_text(file.read_text().replace("orders", "payments"))
    else:
        (tmp_path / "backup" / "token").unlink()
    op = str(uuid4())
    assert delivery.execute(settings, cluster, original.id, original.digest, op).status == "failed"
    assert delivery.reconcile(settings, cluster, original.id, original.digest, op).status == "unknown"


def test_unconfirmed_provider_response_never_repeats(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, cluster = setup_plan(tmp_path)
    original, = delivery.profiles(settings, cluster)
    op = str(uuid4())
    calls = []

    class Dropped:
        def __init__(self, *args: object, check: bool) -> None:
            self.wrote = False
            self.check = check

        def get(self, path: str) -> None:
            if not self.check:
                raise AssertionError
            calls.append("read")
            raise Uncertain

    def run(plan: object, client: Dropped, op: str, *, check: bool) -> None:
        if check:
            client.get("test")
        calls.append("submit")
        client.wrote = True
        raise Uncertain

    monkeypatch.setattr(delivery, "DeliveryClient", Dropped)
    monkeypatch.setattr(delivery.velero, "run", run)
    for method in [delivery.execute, delivery.reconcile, delivery.reconcile]:
        assert method(settings, cluster, original.id, original.digest, op).status == "unknown"
    assert calls == ["submit", "read", "read"]


def test_read_only_transport_rejects_any_write() -> None:
    # No endpoint or execution identity is needed to reject an invalid mutation.
    client = DeliveryClient.__new__(DeliveryClient)
    client.check = True
    client.plan = ActionPlan.model_validate(BASE)
    with pytest.raises(Uncertain):
        client.create("/apis/velero.io/v1/namespaces/velero/backups", {})
    with pytest.raises(delivery.Blocked):
        client.create("/apis/velero.io/v1/namespaces/other/backups", {})
