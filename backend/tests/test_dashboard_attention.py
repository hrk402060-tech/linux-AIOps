from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.dialects.mysql import pymysql
from sqlalchemy.dialects.postgresql import psycopg
from sqlalchemy.orm import Session

from src.models.alert import Alert, AlertConnector
from src.models.baseline import BaselineStatus, BaselineTask
from src.models.cmdb import CmdbServiceApi, CmdbServiceAsset
from src.models.credential_risk import CredentialRiskStatus, CredentialRiskTask
from src.models.exposure import ExposureStatus, ExposureTask
from src.models.incident import Incident
from src.models.monitoring import MonitoringAlertState
from src.models.probes import HttpProbe
from src.models.scan_task import ScanStatus, ScanTask
from src.models.scan_task_removal import ScanTaskRemoval
from src.services.dashboard_access import DashboardScope
from src.services.dashboard_attention import _page_query
from test_asset_scope_dashboard import _context
from test_dashboard_api import _probe_context, _probe_run, _task
from test_dashboard_platform import _asset
from test_user_asset_scope_alerts import _sign_in

PATH = "/api/v1/dashboard/attention"
OPERATIONS = "/api/v1/dashboard?section=operations"


def _probe(asset_id: str, service_id: str, created: datetime) -> HttpProbe:
    return HttpProbe(
        id=str(uuid4()), name="health", service_id=service_id, asset_id=asset_id,
        url="http://192.0.2.81/health", method="HEAD", expected_status=200,
        timeout_seconds=3, status="active", operator_username="admin", created_at=created,
    )


def test_oldest_probe_beyond_500_included_without_counting_old_failures(
    client: TestClient, database_session: Session,
) -> None:
    now = datetime.now(timezone.utc)
    asset, business, application, service = _probe_context("large")
    probes = [_probe(asset.id, service.id, now - timedelta(minutes=i)) for i in range(503)]
    probes[0].status = "disabled"
    failure = _probe_run(probes[-1], business, application, service, "unhealthy", now)
    database_session.add_all([
        asset, business, application, service, *probes, failure,
        CmdbServiceAsset(service_id=service.id, asset_id=asset.id),
        _probe_run(probes[0], business, application, service, "unhealthy", now),
        _probe_run(probes[1], business, application, service, "unhealthy", now - timedelta(seconds=1)),
        _probe_run(probes[1], business, application, service, "healthy", now),
    ])
    database_session.commit()
    result = client.get(OPERATIONS).json()
    assert result["operations"]["active_probes"] == 502
    assert result["operations"]["unobserved_probes"] == 500
    assert result["operations"]["failing_probes"] == result["attention_total"] == 1
    assert result["attention_items"][0]["id"] == failure.id
    assert result["attention_items"][0]["detail"] == "timeout"
    assert client.get(f"{PATH}?kind=probe").json() == {
        "total": 1, "items": result["attention_items"],
    }


def test_dashboard_filters_invalid_evidence_before_paging_without_losing_history(
    client: TestClient, database_session: Session,
) -> None:
    now = datetime.now(timezone.utc)
    asset, business, app, service = _probe_context("current")
    api = CmdbServiceApi(id=str(uuid4()), service_id=service.id, http_method="HEAD",
                         path="/health", code="current", name="current")
    database_session.add_all([asset, business, app, service, api,
                              CmdbServiceAsset(asset_id=asset.id, service_id=service.id)])
    probes = [_probe(asset.id, service.id, now) for _ in range(9)]
    probes[0].api_id = probes[1].api_id = api.id
    probes[0].url += "?sample=1"
    probes[1].url += "z"
    runs = [_probe_run(p, business, app, service, "unhealthy", now - timedelta(seconds=i))
            for i, p in enumerate(probes)]
    runs[2].checked_at = runs[3].checked_at = now - timedelta(hours=2)
    runs[3].status = "healthy"
    probes[4].timeout_seconds += 1
    runs[5].business_id = str(uuid4())
    runs[6].checked_at = now + timedelta(minutes=2)
    runs[7].status = "error"
    runs[8].checked_at = now - timedelta(minutes=20)
    previous = _probe_run(probes[4], business, app, service, "unhealthy", now - timedelta(minutes=1))
    database_session.add_all([*probes, *runs, previous])
    database_session.commit()
    for interval, expected in ((300, [runs[0].id]), (600, [runs[0].id, runs[8].id])):
        client.app.state.platform_runtime["connection"]["collection_interval_seconds"] = interval
        listed = client.get("/api/v1/probes").json()["items"]
        assert {row["latest_run"]["id"] for row in listed} == {run.id for run in runs}
        assert {row["latest_run"]["id"] for row in listed if row["current_status"] == "failed"} == set(expected)
        for url in (OPERATIONS, "/api/v1/dashboard"):
            body = client.get(url).json()
            assert body["operations"]["active_probes"] == len(probes)
            assert body["operations"]["unobserved_probes"] == len(probes) - len(expected)
            assert body["operations"]["failing_probes"] == body["attention_total"] == len(expected)
            assert [item["id"] for item in body["attention_items"]] == expected
        for offset in range(len(expected) + 1):
            page = client.get(f"{PATH}?kind=probe&limit=1&offset={offset}").json()
            assert page["total"] == len(expected)
            assert [item["id"] for item in page["items"]] == expected[offset:offset + 1]


def test_scoped_probe_checks_both_target_and_historical_evidence(
    client: TestClient, database_session: Session,
) -> None:
    user, allowed, hidden = _context(client, database_session)
    now = datetime.now(timezone.utc)
    _, business, application, service = _probe_context("history")
    probe = _probe(allowed, service.id, now)
    visible = _probe_run(probe, business, application, service, "unhealthy", now - timedelta(seconds=1))
    foreign = _probe_run(probe, business, application, service, "healthy", now)
    foreign.asset_id = hidden
    link = CmdbServiceAsset(id=str(uuid4()), service_id=service.id, asset_id=allowed)
    database_session.add_all([business, application, service, link, probe, visible, foreign])
    database_session.commit()
    _sign_in(client, user)
    response = client.get(f"{PATH}?kind=probe")
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["id"] == visible.id
    assert hidden not in response.text
    database_session.delete(link)
    database_session.commit()
    assert client.get(PATH).json() == {"total": 0, "items": []}


def test_monitoring_bridge_counts_only_once_without_hiding_external_alerts(
    client: TestClient, database_session: Session,
) -> None:
    asset = _asset("bridge", "192.0.2.80")
    connector = AlertConnector(
        id="source", name="source", source_type="generic", encrypted_secret=b"cipher",
        nonce=b"0" * 12, key_version="v1", secret_hint="abcd", operator="admin",
    )
    alerts = [
        Alert(
            id=source, connector_id=connector.id, external_id=source, title="CPU",
            description="cpu", status="open", severity="high", asset_id=asset.id,
            asset_name=asset.name, sanitized_payload={}, source_type=source,
            source_key=f"{asset.id}:cpu_percent",
        ) for source in ("platform_monitoring", "external")
    ]
    database_session.add_all([
        asset, connector, *alerts,
        MonitoringAlertState(
            id="cpu", asset_id=asset.id, metric="cpu_percent",
            status="triggered", last_value=98, threshold=85,
        ),
    ])
    database_session.commit()
    result = client.get(OPERATIONS).json()
    assert result["attention_total"] == result["operations"]["active_alerts"] == 2
    assert client.get(f"{PATH}?kind=alert").json()["total"] == 2
    assert client.get(f"{PATH}?kind=monitoring").json()["total"] == 0
    alerts[0].status = "resolved"
    database_session.commit()
    assert client.get(f"{PATH}?kind=monitoring").json()["total"] == 1
    assert client.get(PATH).json()["total"] == 2


def test_task_visibility_and_linked_incidents_share_evidence_checks(
    client: TestClient, database_session: Session,
) -> None:
    user, allowed, hidden = _context(client, database_session)
    now = datetime.now(timezone.utc)
    tasks = [_task(key, key, ScanStatus.FAILED, now, 0) for key in (
        "completed", "failed", "mixed", "archived", "removed",
    )]
    for task in tasks:
        task.asset_ids = [allowed]
    tasks[0].status = ScanStatus.COMPLETED
    tasks[2].findings = [{"asset_id": hidden}]
    tasks[3].archived = True
    database_session.add_all(tasks)
    database_session.flush()
    database_session.add(ScanTaskRemoval(
        id=str(uuid4()), task_id="removed", operator="admin", operator_user_id="admin",
        reason="removed", evidence_snapshot={},
    ))
    for key in ("completed", "mixed", "unknown"):
        database_session.add(Incident(
            id=f"incident-{key}", title=key, description=key, severity="high", status="open",
            asset_id=allowed, asset_name="visible", task_id=key, operator="admin", trace_id=str(uuid4()),
        ))
    database_session.commit()
    _sign_in(client, user)
    result = client.get(PATH).json()
    assert result["total"] == 2
    assert {item["id"] for item in result["items"]} == {"failed", "incident-completed"}
    assert result["items"] == client.get(OPERATIONS).json()["attention_items"]
    for kind in ("incident", "task"):
        assert client.get(f"{PATH}?kind={kind}").json()["items"] == [
            item for item in result["items"] if item["kind"] == kind
        ]


def test_four_task_sources_with_same_timestamp_paginate_stably(
    client: TestClient, database_session: Session,
) -> None:
    now = datetime.now(timezone.utc)
    scan = _task("scan", "scan", ScanStatus.FAILED, now, 0)
    scan.updated_at = now
    database_session.add_all([
        scan,
        BaselineTask(id="baseline", name="baseline", status=BaselineStatus.FAILED,
                     policy_id="linux", policy_version="1", asset_ids=[], asset_snapshot=[], updated_at=now),
        ExposureTask(id="exposure", name="exposure", status=ExposureStatus.FAILED,
                     methodology_version="1", asset_ids=[], asset_snapshot=[], updated_at=now),
        CredentialRiskTask(id="risk", name="risk", status=CredentialRiskStatus.FAILED,
                           policy_version="1", credential_ids=[], credential_snapshot=[], updated_at=now),
    ])
    database_session.commit()
    pages = [client.get(f"{PATH}?kind=task&limit=1&offset={i}").json() for i in range(4)]
    assert all(page["total"] == 4 for page in pages)
    items = [page["items"][0] for page in pages]
    assert items == client.get(OPERATIONS).json()["attention_items"]
    assert {item["id"] for item in items} == {"scan", "baseline", "exposure", "risk"}
    assert all(item["status"] == "failed" and item["target"] == "automation" for item in items)


@pytest.mark.parametrize("query", ["kind=all", "offset=-1", "limit=0", "limit=101"])
def test_attention_rejects_invalid_parameters(client: TestClient, query: str) -> None:
    assert client.get(f"{PATH}?{query}").status_code == 422


@pytest.mark.usefixtures("client")
def test_postgresql_large_scope_uses_bounded_bind_parameters() -> None:
    scope = DashboardScope(
        {f"asset-{i}" for i in range(14000)}, {ScanTask: {f"scan-{i}" for i in range(33000)}},
        dialect="postgresql",
    )
    query, _ = _page_query(scope, 0, 12, None, True)
    compiled = query.compile(dialect=psycopg.dialect(), compile_kwargs={"render_postcompile": True})
    assert len(compiled.params) < 150
    assert "unnest(" in str(compiled)
    assert "strpos(" in str(compiled) and "instr(" not in str(compiled)
    assert {len(v) for v in compiled.params.values() if isinstance(v, list)} >= {14000, 33000}


@pytest.mark.usefixtures("client")
def test_mysql_attention_preserves_source_key_and_enum_bindings() -> None:
    query, _ = _page_query(DashboardScope(None, None), 20, 20, None, False)
    sql = str(query.compile(dialect=pymysql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "concat(monitoring_alert_states.asset_id, ':', monitoring_alert_states.metric)" in sql
    assert "scan_tasks.status = 'failed'" in sql
    assert "baseline_tasks.status = 'FAILED'" in sql
    assert "instr(" in sql and "strpos(" not in sql
    assert "unnest(" not in sql
