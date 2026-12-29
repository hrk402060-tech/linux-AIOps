from collections.abc import Generator
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from time import perf_counter

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from src.models.asset import AssetLifecycleStatus
from src.models.auth import User
from src.models.credential import Credential, CredentialType
from src.models.monitoring import MonitoringAlertState, MonitoringPolicy, MonitoringSnapshot
from test_asset_scope_dashboard import _context
from test_dashboard_platform import _asset
from test_feature_permissions import save_permissions
from test_user_asset_scope_alerts import _sign_in, _user


@pytest.fixture(name="selects")
def capture_selects(database_session: Session) -> Generator[list[str], None, None]:
    queries: list[str] = []
    # TestClient propagates the current context to requests, but not to pre-existing schedulers.
    measuring = ContextVar("measuring", default=False)

    def collect_sql(
        conn: object, cursor: object, statement: str,
        parameters: object, context: object, executemany: bool,
    ) -> None:
        if measuring.get() and statement.lstrip().lower().startswith(("select ", "with ")):
            queries.append(statement.lower())

    engine = database_session.get_bind()
    event.listen(engine, "before_cursor_execute", collect_sql)
    token = measuring.set(True)
    try:
        yield queries
    finally:
        measuring.reset(token)
        event.remove(engine, "before_cursor_execute", collect_sql)


@pytest.mark.parametrize("path", [
    "/api/v1/dashboard", "/api/v1/dashboard/attention", "/api/v1/assets", "/api/v1/alerts",
    "/api/v1/events?page=1&page_size=20", "/api/v1/monitoring/summary", "/api/v1/incidents",
])
def test_private_get_only_transfers_changed_payload(client: TestClient, path: str) -> None:
    first = client.get(path)
    assert first.status_code == 200, first.text
    assert "no-store" in first.headers["cache-control"]
    assert "private" in first.headers["cache-control"]
    tag = first.headers["etag"]
    cached = client.get(path, headers={"If-None-Match": f'"unrelated", W/{tag}'})
    assert cached.status_code == 304
    assert cached.content == b""
    assert cached.headers["etag"] == tag
    assert "no-store" in cached.headers["cache-control"]
    client.headers.pop("authorization")
    denied = client.get(path, headers={"If-None-Match": tag})
    assert denied.status_code == 401
    assert "etag" not in denied.headers


def test_data_and_query_changes_get_fresh_responses(
    client: TestClient, database_session: Session,
) -> None:
    path = "/api/v1/assets"
    tag = client.get(path).headers["etag"]
    headers = {"If-None-Match": tag}
    assert client.get(f"{path}?lifecycle=all", headers=headers).status_code == 200
    assert client.get(f"{path}?lifecycle=invalid", headers=headers).status_code == 400
    database_session.add(_asset("new-host", "192.0.2.11"))
    database_session.commit()
    changed = client.get(path, headers=headers)
    assert changed.status_code == 200
    assert changed.headers["etag"] != tag
    assert [row["name"] for row in changed.json()] == ["new-host"]
    assert "etag" not in client.get("/api/health").headers


def test_revalidation_cannot_reuse_another_principal_or_bypass_revocation(
    client: TestClient, database_session: Session,
) -> None:
    user, allowed, hidden = _context(client, database_session)
    path = "/api/v1/assets"
    admin = client.get(path)
    _sign_in(client, user)
    scoped = client.get(path, headers={"If-None-Match": admin.headers["etag"]})
    assert scoped.status_code == 200
    assert [asset["id"] for asset in scoped.json()] == [allowed]
    assert hidden not in scoped.text
    headers = {"If-None-Match": scoped.headers["etag"]}
    assert client.get(path, headers=headers).status_code == 304
    account = database_session.get(User, user["id"])
    assert account is not None
    account.enabled = False
    database_session.commit()
    assert client.get(path, headers=headers).status_code == 401


@pytest.mark.parametrize("change", ["login", "asset_scope", "access_revision"])
def test_identical_results_are_revalidated_after_access_changes(
    client: TestClient, database_session: Session, change: str,
) -> None:
    user = _user(client)
    save_permissions(client, user["id"], ["assets:read"])
    _sign_in(client, user)
    path = "/api/v1/assets"
    original = client.get(path)
    assert original.json() == []
    headers = {"If-None-Match": original.headers["etag"]}
    assert client.get(path, headers=headers).status_code == 304
    if change == "login":
        _sign_in(client, user)
    else:
        account = database_session.get(User, user["id"])
        assert account is not None
        if change == "asset_scope":
            account.asset_scope = "all" if account.asset_scope == "assigned" else "assigned"
        else:
            account.access_revision += 1
        database_session.commit()
    result = client.get(path, headers=headers)
    assert result.status_code == 200
    assert result.json() == []
    assert result.headers["etag"] != original.headers["etag"]


def test_asset_list_only_reads_credential_summary(
    client: TestClient, database_session: Session, selects: list[str],
) -> None:
    credential = Credential(
        id="cred-1", name="reference", credential_type=CredentialType.PRIVATE_KEY,
        username="ops", encrypted_secret=b"x" * 16000, nonce=b"n" * 12, key_version="v1",
    )
    asset = _asset("with-credential", "192.0.2.50")
    asset.credential = credential
    database_session.add_all([credential, asset, _asset("no-credential", "192.0.2.51")])
    database_session.commit()
    selects.clear()
    response = client.get("/api/v1/assets")
    assert response.status_code == 200
    assert {item["name"]: item["credential"] for item in response.json()} == {
        "with-credential": {
            "id": "cred-1", "name": "reference", "username": "ops", "credential_type": "private_key",
        },
        "no-credential": None,
    }
    assert not any("encrypted_secret" in sql or ".nonce" in sql for sql in selects)
    assert len(selects) == 1


def test_stale_fleet_snapshots_do_not_trigger_per_asset_queries(
    client: TestClient, database_session: Session, selects: list[str],
) -> None:
    when = datetime.now(timezone.utc) - timedelta(days=1)
    for index in range(12):
        asset = _asset(f"stale-{index:02}", f"192.0.2.{index + 1}")
        database_session.add_all([asset, MonitoringSnapshot(
            id=f"snapshot-{index}", asset_id=asset.id, status="offline",
            error_message="unavailable", metrics={}, collected_at=when,
        )])
    database_session.commit()
    selects.clear()
    response = client.get("/api/v1/monitoring/fleet")
    assert response.status_code == 200
    rows = response.json()["assets"]
    assert len(rows) == 12 and all(row["stale"] for row in rows)
    assert all(row["latest_snapshot"]["read_only"] for row in rows)
    assert all(row["latest_snapshot"]["error_message"] == "unavailable" for row in rows)
    assert len(selects) <= 6


def test_monitoring_overview_batches_reads_without_creating_missing_policies(
    client: TestClient, database_session: Session, selects: list[str],
) -> None:
    now = datetime.now(timezone.utc)
    assets = [_asset(f"overview-{i}", f"192.0.2.{i}") for i in range(1, 13)]
    database_session.add_all([
        *assets,
        MonitoringPolicy(
            asset_id=assets[0].id, cpu_threshold=92,
            maintenance_start=now - timedelta(minutes=5),
            maintenance_end=now + timedelta(minutes=5),
        ),
        MonitoringAlertState(
            id="alert", asset_id=assets[0].id, metric="cpu_percent", status="triggered",
            last_value=97, threshold=92, triggered_at=now,
        ),
        MonitoringSnapshot(
            id="online", asset_id=assets[0].id, status="online", metrics={"cpu_percent": 97},
            collected_at=now,
        ),
    ])
    database_session.commit()
    selects.clear()
    result = client.get("/api/v1/monitoring/overview")
    assert result.status_code == 200
    body = result.json()
    assert body["summary"] == {
        "total": 12, "online": 1, "offline": 0, "abnormal": 1, "maintenance": 1,
    }
    assert body["assets"][0]["policy"]["cpu_threshold"] == 92
    assert body["assets"][1]["policy"]["cpu_threshold"] == 85
    assert len(selects) <= 4
    assert database_session.scalar(select(func.count()).select_from(MonitoringPolicy)) == 1


def test_scoped_dashboard_skips_reports_and_execution_logs(
    client: TestClient, database_session: Session, selects: list[str],
) -> None:
    user, allowed, hidden = _context(client, database_session)
    _sign_in(client, user)
    selects.clear()
    response = client.get("/api/v1/dashboard")
    assert response.status_code == 200
    assert allowed in response.text and hidden not in response.text
    assert not any("execution_log" in sql or "report_content" in sql for sql in selects)
    assert not any("alerts.sanitized_payload" in sql for sql in selects)


@pytest.mark.parametrize("path", ["/api/v1/dashboard", "/api/v1/monitoring/summary"])
def test_resource_trends_distinguish_missing_metrics_from_true_zero(
    client: TestClient, database_session: Session, path: str,
) -> None:
    asset = _asset("incomplete-metrics", "192.0.2.52")
    now = datetime.now(timezone.utc)
    database_session.add_all([
        asset,
        MonitoringSnapshot(
            id="partial", asset_id=asset.id, status="online", collected_at=now - timedelta(seconds=1),
            metrics={"cpu_percent": 0, "memory_percent": None},
        ),
        MonitoringSnapshot(
            id="invalid", asset_id=asset.id, status="online", collected_at=now,
            metrics={"cpu_percent": 101, "memory_percent": False, "disk_percent": 98.75},
        ),
    ])
    database_session.commit()
    response = client.get(path)
    assert response.status_code == 200
    points = response.json()["resource_trends"]
    assert [(p["cpu_percent"], p["memory_percent"], p["disk_percent"]) for p in points] == [
        (0.0, None, None), (None, None, 98.75),
    ]
    if path == "/api/v1/dashboard":
        assert response.json()["resource_alerts"] == {"cpu": 0, "memory": 0, "disk": 1}


def test_dashboard_reuses_authorized_rows_without_truncating_totals(
    client: TestClient, database_session: Session, selects: list[str],
) -> None:
    assets = [_asset(f"host-{i:03}", f"192.0.2.{i}") for i in range(1, 104)]
    assets[-2].lifecycle_status = AssetLifecycleStatus.DISABLED
    assets[-1].lifecycle_status = AssetLifecycleStatus.ARCHIVED
    database_session.add_all(assets)
    database_session.add(MonitoringPolicy(asset_id=assets[100].id, cpu_threshold=15))
    database_session.add(MonitoringSnapshot(
        id="latest", asset_id=assets[100].id, status="online",
        metrics={"cpu_percent": 18}, collected_at=datetime.now(timezone.utc),
    ))
    database_session.commit()
    selects.clear()
    start = perf_counter()
    response = client.get("/api/v1/dashboard")
    first_ms = (perf_counter() - start) * 1000
    queries = selects.copy()
    selects.clear()
    start = perf_counter()
    cached = client.get("/api/v1/dashboard", headers={"If-None-Match": response.headers["etag"]})
    cached_ms = (perf_counter() - start) * 1000
    print(
        f"dashboard first: {len(queries)} SELECT, {len(response.content)} bytes, {first_ms:.1f} ms; "
        f"recheck: {len(selects)} SELECT, {len(cached.content)} bytes, {cached_ms:.1f} ms"
    )
    assert response.status_code == 200
    assert cached.status_code == 304 and cached.content == b""
    payload = response.json()
    assert payload["assets"] == {
        "total": 102, "online": 1, "offline": 0, "disabled": 1, "unknown": 100,
    }
    assert len(payload["monitoring_assets"]) == 100
    assert payload["resource_alerts"] == {"cpu": 1, "memory": 0, "disk": 0}
    windows = [query for query in queries if "row_number() over" in query]
    assert sum("monitoring_snapshots" in sql for sql in windows) == 1
    assert sum("vulnerability_findings" in sql for sql in windows) == 1
    assert not any("knowledge_advisories" in sql for sql in queries)
    assert sum("from knowledge_sources" in sql for sql in queries) == 1
    assert sum("group by scan_tasks.status" in sql for sql in queries) == 1
    assert not any("execution_log" in sql or "report_content" in sql for sql in queries)
    assert not any("knowledge_sync_runs.message" in sql for sql in queries)
    assert sum("from alerts " in sql and "count(" in sql for sql in queries) == 1
    assert sum("from incidents " in sql and "count(" in sql for sql in queries) == 1
