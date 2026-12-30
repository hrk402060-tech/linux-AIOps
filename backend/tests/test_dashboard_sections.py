from datetime import datetime, timezone
from time import perf_counter

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import Session

from src.models.asset import Asset
from src.models.monitoring import MonitoringAlertState, MonitoringSnapshot
from src.models.scan_task import ScanStatus
from test_asset_scope_dashboard import _context
from test_dashboard_api import _finding, _task
from test_dashboard_platform import _asset
from test_feature_permissions import create_managed_user as create_managed_user, save_permissions
from test_management_reads import capture_selects as capture_selects
from test_user_asset_scope_alerts import _sign_in


PATH = "/api/v1/dashboard"
SECTIONS = {
    "operations": {"operations", "attention_items", "attention_total", "active_alerts"},
    "services": {"assets", "service_health", "catalog", "vulnerabilities", "resource_trends"},
    "history": {"knowledge", "recent_scans"},
}


def test_sections_match_full_dashboard_without_duplicate_queries(
    client: TestClient, database_session: Session, selects: list[str],
) -> None:
    now = datetime.now(timezone.utc)
    assets = [_asset(f"host-{i:03}", f"192.0.2.{i}") for i in range(1, 104)]
    task = _task("scan", "scan", ScanStatus.FAILED, now, 1)
    database_session.add_all([
        *assets, task, _finding(task, assets[0], "CVE-2026-1234", "high", "confirmed", now),
        MonitoringSnapshot(id="online", asset_id=assets[0].id, status="online",
                           metrics={"cpu_percent": 97}, collected_at=now),
        MonitoringAlertState(id="alert", asset_id=assets[0].id, metric="cpu_percent",
                             status="triggered", last_value=97, threshold=92, triggered_at=now),
    ])
    database_session.commit()
    selects.clear()
    full = client.get(PATH)
    assert full.status_code == 200, full.text
    query_budget = len(selects)
    print(f"full: {query_budget} SELECT, {len(full.content)} bytes")
    selects.clear()
    size = 0
    for section, keys in SECTIONS.items():
        start, count = perf_counter(), len(selects)
        result = client.get(PATH, params={"section": section})
        print(f"{section}: {len(selects) - count} SELECT, {len(result.content)} bytes, "
              f"{(perf_counter() - start) * 1000:.1f} ms")
        assert result.status_code == 200, result.text
        assert result.json() == {key: full.json()[key] for key in keys}
        size += len(result.content)
    assert size < len(full.content)
    assert len(selects) < query_budget
    assert not any("monitoring_policies" in sql for sql in selects)
    for table in ("monitoring_snapshots", "vulnerability_findings"):
        assert sum(table in sql and "row_number() over" in sql for sql in selects) == 1


def test_scoped_sections_skip_unrelated_work_and_filter_mixed_evidence(
    client: TestClient, database_session: Session, selects: list[str],
) -> None:
    user, allowed, hidden = _context(client, database_session)
    now = datetime.now(timezone.utc)
    visible = _task("visible", "visible", ScanStatus.COMPLETED, now, 0)
    mixed = _task("mixed", "mixed", ScanStatus.FAILED, now, 0)
    persistent = _task("evidence", "evidence", ScanStatus.FAILED, now, 0)
    for task in (visible, mixed, persistent):
        task.asset_ids = [allowed]
    mixed.asset_snapshot = [{"id": hidden}]
    database_session.add_all([visible, mixed, persistent])
    database_session.flush()
    database_session.add(_finding(
        persistent, database_session.get(Asset, hidden), "CVE-2026-1234", "high", "confirmed", now,
    ))
    database_session.commit()
    _sign_in(client, user)
    full = client.get(PATH).json()
    assert [task["id"] for task in full["recent_scans"]] == ["visible"]
    unrelated = {
        "operations": ("monitoring_snapshots", "knowledge_sources"),
        "services": ("scan_tasks", "baseline_tasks", "knowledge_sources"),
        "history": ("monitoring_snapshots", "cmdb_services", "baseline_tasks", "http_probes"),
    }
    for section, keys in SECTIONS.items():
        selects.clear()
        response = client.get(PATH, params={"section": section})
        assert response.status_code == 200, response.text
        assert response.json() == {key: full[key] for key in keys}
        assert hidden not in response.text
        assert not any(table in sql for sql in selects for table in unrelated[section])


def test_history_limit_applies_after_scope_and_archive_checks(
    client: TestClient, database_session: Session,
) -> None:
    user, allowed, hidden = _context(client, database_session)
    now = datetime.now(timezone.utc)
    for index in range(48):
        task_id = f"scan-{index:02}"
        task = _task(task_id, task_id, ScanStatus.COMPLETED, now, 0)
        task.asset_ids = [allowed]
        if index < 40:
            task.findings = [{"asset_id": hidden}]
        task.archived = index == 40
        database_session.add(task)
    database_session.commit()
    _sign_in(client, user)
    response = client.get(PATH, params={"section": "history"})
    assert response.status_code == 200, response.text
    assert [row["id"] for row in response.json()["recent_scans"]] == [
        "scan-41", "scan-42", "scan-43", "scan-44", "scan-45",
    ]


@pytest.mark.parametrize("suffix", [*(f"?section={key}" for key in SECTIONS), "/attention"])
def test_section_validators_respect_scope_and_revocation(
    client: TestClient, suffix: str, managed_user: tuple[TestClient, str],
) -> None:
    account, user_id = managed_user
    save_permissions(client, user_id, ["dashboard:read"])
    path = f"{PATH}{suffix}"
    admin = client.get(path)
    result = account.get(path, headers={"If-None-Match": admin.headers["etag"]})
    assert result.status_code == 200
    assert "no-store" in result.headers["cache-control"]
    headers = {"If-None-Match": result.headers["etag"]}
    assert account.get(path, headers=headers).status_code == 304
    assert account.get(PATH, headers=headers).status_code == 200
    save_permissions(client, user_id, [])
    denied = account.get(path, headers=headers)
    assert denied.status_code == 403
    assert "etag" not in denied.headers


def test_attention_paging_reads_only_requested_sources(
    client: TestClient, database_session: Session, selects: list[str],
) -> None:
    asset = _asset("pager", "192.0.2.172")
    now = datetime.now(timezone.utc)
    database_session.add(asset)
    database_session.add_all([
        MonitoringAlertState(
            id=f"alert-{i:03}", asset_id=asset.id, metric=f"metric_{i}",
            status="triggered", last_value=99, threshold=85,
            triggered_at=now if i < 26 else None,
        ) for i in range(27)
    ])
    database_session.commit()
    selects.clear()
    page = client.get(f"{PATH}/attention?kind=monitoring&offset=20&limit=20")
    print(f"monitoring page: {len(selects)} SELECT, {len(page.content)} bytes")
    assert page.status_code == 200, page.text
    assert page.json()["total"] == 27
    assert len(page.json()["items"]) == 7
    assert page.json()["items"][-1]["occurred_at"] is None
    assert len(selects) == 1
    assert "limit" in selects[0] and "offset" in selects[0]
    assert not any(table in selects[0] for table in ("http_probes", "scan_tasks", "incidents"))
    first = client.get(f"{PATH}/attention?limit=20").json()
    operations = client.get(f"{PATH}?section=operations").json()
    assert operations["attention_total"] == first["total"] == 27
    assert operations["attention_items"] == first["items"][:12]
    combined = first["items"] + page.json()["items"]
    assert len(combined) == len({entry["id"] for entry in combined}) == 27
    assert client.get(f"{PATH}/attention?offset=27").json() == {"total": 27, "items": []}


def test_scoped_attention_avoids_unrelated_task_evidence(
    client: TestClient, database_session: Session, selects: list[str],
) -> None:
    user, _, _ = _context(client, database_session)
    _sign_in(client, user)
    for kind in ("alert", "probe", "monitoring", "incident"):
        selects.clear()
        result = client.get(f"{PATH}/attention?kind={kind}")
        assert result.json() == {"total": 0, "items": []}
        forbidden = ["scan_schedules", "baseline_tasks", "exposure_tasks"]
        if kind != "probe":
            forbidden.append("config_snapshot")
        assert "config_snapshot" not in result.text
        if kind != "incident":
            forbidden.append("scan_tasks")
        assert not any(table in sql for sql in selects for table in forbidden)


def test_dashboard_rejects_unknown_sections(client: TestClient) -> None:
    assert client.get(PATH, params={"section": "invalid"}).status_code == 422
