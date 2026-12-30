from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from src.models.auth import User
from src.models.kubernetes_cluster import KubernetesCluster, KubernetesClusterAudit
from src.models.kubernetes_collection import KubernetesCollectionRun
from src.services import kubernetes_delivery as delivery
from test_kubernetes_change_preflight import seed_snapshot
from test_kubernetes_clusters_api import BASE, create
from test_kubernetes_helm_approvals import as_user

pytest_plugins = ("test_kubernetes_clusters_api",)
APPROVE = {"decision": "approve", "reason": "已核对变更方案"}


def setup_cluster(client: TestClient, age: int = 0) -> tuple[str, dict[str, object]]:
    cluster = create(client)
    url = f"{BASE}/clusters/{cluster['id']}"
    seed_snapshot(client, url, age=age)
    return f"{url}/operations", {
        "profile_id": "test-plan", "expected_revision": cluster["revision"],
        "reason": "例行维护窗口", "request_id": str(uuid4()),
    }


@pytest.fixture
def plan(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    profile = SimpleNamespace(id="test-plan", action="backup", label="财务备份", summary="命名空间归档",
                              digest="a" * 64, available=True, reason="")
    monkeypatch.setattr(delivery, "profiles", lambda settings, cluster: [profile])
    monkeypatch.setattr(delivery, "execute", lambda *args: pytest.fail("Unexpected execution"))
    monkeypatch.setattr(delivery, "reconcile", lambda *args: pytest.fail("Unexpected reconciliation"))
    return profile


def requester(client: TestClient) -> None:
    client.cookies.set(client.app.state.runtime_settings.auth_cookie_name, "cluster-test-cookie")


def submit(client: TestClient, url: str, payload: dict[str, object]) -> str:
    response = client.post(url, json=payload)
    assert response.status_code == 201, response.text
    row = response.json()
    assert row["status"] == "pending" and not row["can_review"] and not row["can_execute"]
    return f"{url}/{row['id']}"


def approve(client: TestClient, item: str) -> None:
    response = client.post(f"{item}/review", json=APPROVE)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "approved" and not response.json()["can_execute"]


def test_disabled_and_invalid_inputs(kclient: TestClient) -> None:
    url, payload = setup_cluster(kclient)
    kclient.app.state.runtime_settings.kubernetes_delivery_root = ""
    assert kclient.get(f"{url}/profiles").json() == {"items": []}
    assert kclient.post(url, json=payload).status_code == 409
    for extra in ({"request_id": "bad"}, {"reason": "     "}, {"expected_revision": True}, {"alternate": "no-echo"}):
        result = kclient.post(url, json={**payload, **extra})
        assert result.status_code == 422 and "no-echo" not in result.text
    assert kclient.get(url).json() == {"items": [], "total": 0}
    as_user(kclient, "operator")
    assert kclient.get(url).status_code == kclient.post(url, json=payload).status_code == 403
    kclient.cookies.clear()
    assert kclient.get(url).status_code == 401


def test_invalid_catalog_is_redacted_and_history_still_loads(kclient: TestClient) -> None:
    url, payload = setup_cluster(kclient)
    kclient.app.state.runtime_settings.kubernetes_delivery_root = "invalid-private-path"
    result = kclient.get(f"{url}/profiles")
    assert result.status_code == 503 and "invalid-private-path" not in result.text
    assert kclient.get(url).json() == {"items": [], "total": 0}
    assert kclient.post(url, json=payload).status_code == 409


def test_idempotent_submission_and_final_rejection(kclient: TestClient, plan: SimpleNamespace) -> None:
    url, payload = setup_cluster(kclient)
    catalog = kclient.get(f"{url}/profiles")
    assert catalog.json()["items"][0]["available"] and plan.digest not in catalog.text
    item = submit(kclient, url, payload)
    assert submit(kclient, url, payload) == item
    assert kclient.post(url, json={**payload, "reason": "完全不同的新申请"}).status_code == 409
    assert kclient.get(url).json()["total"] == 1
    assert kclient.post(f"{item}/review", json=APPROVE).status_code == 409
    assert kclient.post(f"{item}/execute", json={}).status_code == 409
    as_user(kclient)
    assert kclient.get(url).json()["items"][0]["can_review"]
    rejected = kclient.post(f"{item}/review", json={**APPROVE, "decision": "reject"})
    assert rejected.json()["status"] == "rejected"
    assert kclient.post(f"{item}/review", json=APPROVE).status_code == 409
    requester(kclient)
    assert kclient.post(f"{item}/execute", json={}).status_code == 409


@pytest.mark.parametrize("change", ["scope", "plan", "unavailable", "reviewer", "age", "policy", "expiry"])
def test_approved_execution_rechecks_authority_and_freshness(
    kclient: TestClient, plan: SimpleNamespace, change: str,
) -> None:
    from src.models.kubernetes_operation import KubernetesOperation

    url, payload = setup_cluster(kclient)
    item = submit(kclient, url, payload)
    as_user(kclient)
    approve(kclient, item)
    assert kclient.post(f"{item}/execute", json={}).status_code == 409
    requester(kclient)
    assert kclient.get(url).json()["items"][0]["can_execute"]
    earlier = datetime.now(timezone.utc) - timedelta(hours=2)
    with kclient.app.state.session_factory() as session:
        if change == "scope":
            session.execute(update(KubernetesCluster).values(revision=55))
        elif change == "reviewer":
            session.execute(update(User).where(User.username == "review-admin").values(enabled=False))
        elif change == "age":
            session.execute(update(KubernetesCollectionRun).values(finished_at=earlier))
        elif change == "policy":
            kclient.app.state.runtime_settings.kubernetes_api_allowed_cidrs = "192.0.2.0/24"
        elif change == "expiry":
            session.execute(update(KubernetesOperation).values(expires_at=earlier))
        elif change == "plan":
            plan.digest = "b" * 64
        else:
            plan.available = False
        session.commit()
    row = kclient.get(url).json()["items"][0]
    assert not row["can_execute"]
    if change == "expiry":
        assert row["status"] == "expired"
    assert kclient.post(f"{item}/execute", json={}).status_code == 409


def test_stale_cluster_disallows_new_requests(kclient: TestClient, plan: SimpleNamespace) -> None:
    url, payload = setup_cluster(kclient, age=7200)
    catalog = kclient.get(f"{url}/profiles").json()["items"]
    assert not catalog[0]["available"] and catalog[0]["reason"]
    assert kclient.post(url, json=payload).status_code == 409


def test_uncertain_execution_survives_reopen_and_holds_cluster_until_reconciled(
    kclient: TestClient, plan: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    url, payload = setup_cluster(kclient)
    first = submit(kclient, url, payload)
    second = submit(kclient, url, {**payload, "request_id": str(uuid4())})
    as_user(kclient)
    approve(kclient, first)
    approve(kclient, second)
    requester(kclient)
    calls = []

    def uncertain(*args: object) -> None:
        calls.append(args[-1])
        raise TimeoutError("untrusted response")

    monkeypatch.setattr(delivery, "execute", uncertain)
    failed = kclient.post(f"{first}/execute", json={})
    assert failed.json()["status"] == "unknown" and "untrusted response" not in failed.text
    assert failed.json()["can_reconcile"]
    kclient.app.state.session_factory.kw["bind"].dispose()
    for item in [first, second]:
        assert kclient.post(f"{item}/execute", json={}).status_code == 409
    assert calls == [first.split("/")[-1]]
    plan.available = False
    assert kclient.post(f"{first}/reconcile", json={}).json()["status"] == "unknown"
    plan.available = True
    monkeypatch.setattr(delivery, "reconcile", lambda *args: SimpleNamespace(status="succeeded", result="核对完成"))
    result = kclient.post(f"{first}/reconcile", json={}).json()
    assert result["status"] == "succeeded" and not result["can_reconcile"]
    assert kclient.post(f"{first}/reconcile", json={}).status_code == 409
    monkeypatch.setattr(delivery, "execute", lambda *args: SimpleNamespace(status="running", result="已受理"))
    assert kclient.post(f"{second}/execute", json={}).json()["status"] == "running"
    with kclient.app.state.session_factory() as session:
        events = session.scalars(select(KubernetesClusterAudit).where(
            KubernetesClusterAudit.trace_id == result["trace_id"],
        )).all()
        assert {"pending", "approved", "running", "unknown", "succeeded"} <= {item.outcome for item in events}
        assert all("untrusted response" not in str(item.detail) for item in events)


def test_inflight_execution_cannot_replay_or_overwrite_terminal_observation(
    kclient: TestClient, plan: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    started, release = Event(), Event()
    url, payload = setup_cluster(kclient)
    first = submit(kclient, url, payload)
    second = submit(kclient, url, {**payload, "request_id": str(uuid4())})
    as_user(kclient)
    approve(kclient, first)
    approve(kclient, second)
    requester(kclient)
    calls = []

    def delayed(*args: object) -> SimpleNamespace:
        calls.append(args[-1])
        started.set()
        assert release.wait(timeout=12)
        return SimpleNamespace(status="running", result="迟到的提交回执")

    monkeypatch.setattr(delivery, "execute", delayed)
    monkeypatch.setattr(delivery, "reconcile", lambda *args: SimpleNamespace(status="succeeded", result="核验通过"))
    with ThreadPoolExecutor(max_workers=1) as pool:
        early = pool.submit(kclient.post, f"{first}/execute", json={})
        try:
            assert started.wait(timeout=8)
            for active in [first, second]:
                assert kclient.post(f"{active}/execute", json={}).status_code == 409
            assert kclient.post(f"{first}/reconcile", json={}).json()["status"] == "succeeded"
        finally:
            release.set()
        assert early.result(timeout=8).json()["status"] == "succeeded"
    assert calls == [first.split("/")[-1]]
