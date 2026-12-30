from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from src.models.kubernetes_cluster import KubernetesCluster
from src.models.kubernetes_collection import KubernetesCollectionRun
from src.services import kubernetes_overview_collect as collect
from src.services.kubernetes_cluster_target_policy import KubernetesTargetPolicy
from src.services.kubernetes_overview_projection import safe_error
from src.services.kubernetes_prometheus import expire_metrics
from test_kubernetes_clusters_api import BASE, create

pytest_plugins = ("test_kubernetes_clusters_api",)
NOW = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)


def test_unrecognized_error_codes_are_not_passed_through() -> None:
    assert safe_error("nodes", "private_response")["code"] == "collection_failed"
    assert safe_error("nodes", "tls_error")["code"] == "tls_error"


def _run(client: TestClient, cluster_id: str, state: str, when: datetime) -> KubernetesCollectionRun:
    return KubernetesCollectionRun(
        cluster_id=cluster_id, state=state, source="periodic", trace_id=f"{cluster_id}-{when}",
        cluster_revision=1, credential_revision=1, requested_at=when, finished_at=when,
        policy_digest=KubernetesTargetPolicy.from_settings(client.app.state.runtime_settings).digest,
    )


@pytest.mark.parametrize("with_snapshot", [False, True])
def test_latest_failed_read_has_its_own_time_and_sanitized_errors(
    kclient: TestClient, with_snapshot: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cluster_id = create(kclient)["id"]
    monkeypatch.setattr(collect, "read_kind", lambda *_: collect.KindResult("failed", [], "network_error"))
    projection, state = collect.collect_overview(None, None)
    assert state == "failed" and len(projection["errors"]) == 9
    projection["errors"][0]["message"] = "private-upstream"
    projection["errors"].append({"resource": "private-resource", "code": "private_code"})
    with kclient.app.state.session_factory() as session:
        if with_snapshot:
            old = _run(kclient, cluster_id, "partial", NOW - timedelta(minutes=12))
            old.projection = {
                "observed_at": old.finished_at.isoformat(), "counts": {"nodes": 2},
                "errors": [{"resource": "nodes", "code": "upstream_forbidden"}],
                "metrics": {"source": "metrics.k8s.io", "sample_time": old.finished_at.isoformat(),
                            "cpu_percent": 96, "memory_percent": 93, "state": "complete"},
            }
            session.add(old)
        failed = _run(kclient, cluster_id, state, NOW)
        failed.projection = projection
        session.add(failed)
        session.commit()
    data = kclient.get(f"{BASE}/clusters/{cluster_id}/overview").json()
    assert len(data["errors"]) == 9
    assert {error["code"] for error in data["errors"]} == {"network_error", "nodes_unavailable"}
    assert "private" not in str(data) and "upstream_forbidden" not in str(data)
    assert datetime.fromisoformat(data["collection_finished_at"]) == NOW
    assert data["counts"]["nodes"] == (2 if with_snapshot else None)
    assert data["metrics"]["cpu_percent"] is None
    assert data["freshness"] == ("stale" if with_snapshot else "unavailable")


def test_list_batches_current_status_and_excludes_outdated_runs(kclient: TestClient) -> None:
    cases = ["failed", "disabled", "old_revision", "old_policy", "old_credential", "revoked", "paused"]
    ids = {name: create(kclient, name)["id"] for name in cases}
    with kclient.app.state.session_factory() as session:
        engine = session.get_bind()
        for name, cluster_id in ids.items():
            row = session.get(KubernetesCluster, cluster_id)
            run = _run(kclient, cluster_id, "failed", NOW)
            if name == "disabled":
                row.lifecycle = "disabled"
            elif name == "old_revision":
                run.cluster_revision = 0
            elif name == "old_policy":
                run.policy_digest = "old"
            elif name == "old_credential":
                row.credential.credential_revision = 2
            elif name == "revoked":
                run.source = "manual"
            elif name == "paused":
                row.collection_interval_seconds = 0
            else:
                session.add(_run(kclient, cluster_id, "complete", NOW - timedelta(seconds=60)))
            session.add(run)
        session.commit()
    selects: list[str] = []

    def capture(_conn: object, _cursor: object, sql: str, *_: object) -> None:
        if sql.strip().upper().startswith("SELECT") and "kubernetes_" in sql:
            selects.append(sql)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        items = kclient.get(f"{BASE}/clusters").json()["items"]
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert len(items) == len(cases)
    for item in items:
        assert item["connection_status"] == "connected" and item["authorization_status"] == "verified"
        if item["name"] == "failed":
            assert item["collection_state"] == "failed"
            assert datetime.fromisoformat(item["collection_finished_at"]) == NOW
        else:
            assert item["collection_state"] == "unobserved" and item["collection_finished_at"] is None
    assert len(selects) <= 4
    assert not any("encrypted_config" in sql or "projection" in sql for sql in selects)


def test_manual_status_visible_only_for_valid_requester_revision(kclient: TestClient) -> None:
    cluster_id = create(kclient)["id"]
    run_id = kclient.post(f"{BASE}/clusters/{cluster_id}/refresh").json()["run_id"]
    assert kclient.get(f"{BASE}/clusters").json()["items"][0]["collection_state"] == "queued"
    with kclient.app.state.session_factory() as session:
        session.get(KubernetesCollectionRun, run_id).requester_revision += 1
        session.commit()
    assert kclient.get(f"{BASE}/clusters").json()["items"][0]["collection_state"] == "unobserved"


def test_invalid_policy_keeps_list_readable_without_history(
    kclient: TestClient, caplog: pytest.LogCaptureFixture,
) -> None:
    cluster_id = create(kclient)["id"]
    with kclient.app.state.session_factory() as session:
        engine = session.get_bind()
        session.add(_run(kclient, cluster_id, "failed", NOW))
        session.commit()
    kclient.app.state.runtime_settings.kubernetes_api_allowed_cidrs = "invalid-cidr-private"
    queries: list[str] = []

    def capture(_conn: object, _cursor: object, sql: str, *_: object) -> None:
        if KubernetesCollectionRun.__tablename__ in sql:
            queries.append(sql)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        response = kclient.get(f"{BASE}/clusters")
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["id"] == cluster_id
    assert item["collection_state"] == "unobserved" and item["collection_finished_at"] is None
    assert not queries
    assert "target_policy_invalid" in caplog.text
    assert "invalid-cidr-private" not in caplog.text + response.text
    assert kclient.get(f"{BASE}/clusters/{cluster_id}/overview").status_code == 400


@pytest.mark.parametrize("source", ["metrics.k8s.io", "prometheus"])
@pytest.mark.parametrize("freshness", ["fresh", "stale", "unavailable"])
def test_metric_expiry_for_both_sources(source: str, freshness: str) -> None:
    metrics = {"source": source, "state": "complete", "cpu_percent": 96, "memory_percent": 93,
               "cpu_cores": 1, "memory_bytes": 10, "sample_time": NOW.isoformat()}
    fresh = expire_metrics(metrics, NOW, 60, freshness)
    if freshness == "fresh":
        assert datetime.fromisoformat(fresh["expires_at"]) == NOW + timedelta(seconds=180)
        assert fresh["cpu_percent"] == 96
    else:
        assert fresh["expired"] is True and fresh["cpu_percent"] is None
    expired = expire_metrics(metrics, NOW + timedelta(seconds=180), 60, freshness)
    assert expired["expired"] is True
    assert all(expired[key] is None for key in ("cpu_percent", "memory_percent", "cpu_cores", "memory_bytes"))
    assert metrics["cpu_percent"] == 96
