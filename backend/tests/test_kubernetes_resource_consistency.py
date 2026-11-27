from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from src.models.kubernetes_collection import KubernetesCollectionRun
from src.models.kubernetes_resource_snapshot import KubernetesResourceSnapshot
from src.services.kubernetes_overview_metrics import unavailable_metrics
from test_kubernetes_clusters_api import BASE, create

pytest_plugins = ("test_kubernetes_clusters_api",)


def _queued_run(client: TestClient, url: str) -> str:
    response = client.post(f"{url}/refresh")
    assert response.status_code == 202, response.text
    run_id: str = response.json()["run_id"]
    with client.app.state.session_factory() as session:
        run = session.get(KubernetesCollectionRun, run_id)
        assert run is not None
        run.requested_at = datetime.now(timezone.utc)
        session.commit()
    return run_id


def _publish_nodes(
    kclient: TestClient, run_id: str, *, name: str = "node-a",
    kind_state: str = "complete", observed_count: int = 1, finished_age_seconds: int = 0,
) -> str:
    now = datetime.now(timezone.utc) - timedelta(seconds=finished_age_seconds)
    with kclient.app.state.session_factory() as session:
        run = session.get(KubernetesCollectionRun, run_id)
        assert run is not None
        run.state, run.finished_at = "partial", now
        total = observed_count if kind_state == "complete" else None
        run.projection = {
            "observed_at": now.isoformat(),
            "resources": {
                "nodes": {"state": kind_state, "observed_count": observed_count, "total": total},
            },
            "counts": {"nodes": total, "nodes_ready": total},
            "metrics": unavailable_metrics(total, "metrics_no_valid_samples"),
        }
        session.add(KubernetesResourceSnapshot(
            run_id=run.id, cluster_id=run.cluster_id, kind="nodes",
            uid="node-uid", name=name, observed_at=now,
            projection={"kind": "Node", "uid": "node-uid", "name": name, "ready": True},
        ))
        session.commit()
    return now.isoformat()


def test_node_inventory_is_complete_when_metrics_are_unavailable(kclient: TestClient) -> None:
    cluster = create(kclient)
    url = f"{BASE}/clusters/{cluster['id']}"
    run_id = _queued_run(kclient, url)
    captured_at = _publish_nodes(kclient, run_id)
    overview = kclient.get(f"{url}/overview")
    assert overview.status_code == 200
    data = overview.json()
    assert data["run_id"] == data["snapshot_run_id"] == run_id
    assert data["collection_state"] == "partial"
    assert data["counts"]["nodes"] == 1
    assert data["metrics"]["state"] == "unavailable"

    response = kclient.get(f"{url}/resources/nodes", params={"snapshot_run_id": run_id})
    assert response.status_code == 200
    listing = response.json()
    assert listing["run_id"] == run_id and listing["observed_at"] == captured_at == data["observed_at"]
    assert listing["state"] == "partial" and listing["resource_state"] == "complete"
    assert listing["total"] == listing["resource_total"] == listing["available_count"] == 1
    assert listing["browse_complete"] is True and listing["partial"] is False

    preflight = kclient.post(f"{url}/change-preflight", json={
        "expected_revision": cluster["revision"], "action": "scale", "additional_nodes": 1,
    })
    assert preflight.status_code == 200
    result = preflight.json()
    assert result["status"] == "blocked" and result["execution_available"] is False
    assert any(check["code"] == "snapshot" and check["status"] == "blocked" for check in result["checks"])


@pytest.mark.parametrize(("kind_state", "observed_count", "resource_total"), [
    ("partial", 1, None),
    ("complete", 1001, 1001),
])
def test_inventory_distinguishes_incomplete_collection_from_limited_browsing(
    kclient: TestClient, kind_state: str, observed_count: int, resource_total: int | None,
) -> None:
    cluster = create(kclient)
    url = f"{BASE}/clusters/{cluster['id']}"
    run_id = _queued_run(kclient, url)
    _publish_nodes(kclient, run_id, kind_state=kind_state, observed_count=observed_count)
    response = kclient.get(f"{url}/resources/nodes", params={"snapshot_run_id": run_id})
    assert response.status_code == 200
    body = response.json()
    assert body["resource_state"] == kind_state and body["resource_total"] == resource_total
    assert body["available_count"] == 1
    assert body["partial"] is True and body["browse_complete"] is False and body["total"] is None
    filtered = kclient.get(f"{url}/resources/nodes", params={"search": "absent"}).json()
    assert filtered["available_count"] == 0 and filtered["resource_total"] == resource_total
    assert filtered["total"] is None


def test_overview_and_resources_pin_the_same_snapshot_across_refresh(kclient: TestClient) -> None:
    cluster = create(kclient)
    url = f"{BASE}/clusters/{cluster['id']}"
    resource = f"{url}/resources/nodes"
    first = _queued_run(kclient, url)
    first_time = _publish_nodes(kclient, first, name="first-node")
    second = _queued_run(kclient, url)

    pending = kclient.get(f"{url}/overview").json()
    assert pending["collection_state"] == "queued"
    assert pending["run_id"] == second and pending["snapshot_run_id"] == first
    # A stale list/detail pin must not silently follow an in-progress or replacement batch.
    assert kclient.get(resource, params={"snapshot_run_id": second}).status_code == 409
    second_time = _publish_nodes(kclient, second, name="second-node", finished_age_seconds=1)
    current = kclient.get(f"{url}/overview").json()
    assert current["snapshot_run_id"] == second
    assert kclient.get(resource).json()["run_id"] == second
    for run_id, node, captured_at in (
        (first, "first-node", first_time), (second, "second-node", second_time),
    ):
        params = {"snapshot_run_id": run_id}
        listing = kclient.get(resource, params=params).json()
        detail = kclient.get(f"{resource}/node-uid", params=params).json()
        assert listing["run_id"] == detail["run_id"] == run_id
        assert listing["observed_at"] == detail["observed_at"] == captured_at
        assert listing["items"][0]["name"] == detail["item"]["name"] == node

    other = create(kclient, "other-cluster")
    other_resource = f"{BASE}/clusters/{other['id']}/resources/nodes"
    assert kclient.get(other_resource, params={"snapshot_run_id": first}).status_code == 409
    assert kclient.get(f"{other_resource}/node-uid", params={"snapshot_run_id": first}).status_code == 409
    kclient.app.state.runtime_settings.kubernetes_api_allowed_cidrs = "192.0.2.0/24"
    assert kclient.get(resource, params={"snapshot_run_id": first}).status_code == 409
    assert kclient.get(f"{resource}/node-uid", params={"snapshot_run_id": first}).status_code == 409
