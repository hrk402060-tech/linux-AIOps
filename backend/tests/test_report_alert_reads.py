from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from src.models.alert import Alert, AlertConnector, AlertTimeline, RootCauseAnalysis
from src.models.alert_notification import AlertNotification
from src.models.diagnostic_job import DiagnosticJob
from src.models.recovery import RecoveryEvaluation, RecoveryVerification
from src.models.report import ScanReport
from src.models.scan_task import ScanStatus
from src.services import alerts, reports
from test_dashboard_api import _finding, _task
from test_dashboard_platform import _asset
from test_management_reads import capture_selects as capture_selects


def test_report_scope_batches_all_evidence_without_files(
    database_session: Session, selects: list[str],
) -> None:
    session = database_session
    now = datetime.now(timezone.utc)
    allowed = _asset("allowed", "192.0.2.11")
    hidden = _asset("hidden", "192.0.2.12")
    session.add_all([allowed, hidden])
    tasks = [_task(str(i), str(i), ScanStatus.COMPLETED, now, 0) for i in range(50)]
    rows = [ScanReport(
        id=task.id, scan_task_id=task.id, scan_task_name=task.name, format="pdf",
        status="completed", asset_snapshot=[], finding_snapshot=[], vulnerability_summary={},
        generated_by="test", file_content=b"file",
    ) for task in tasks]
    for task in tasks:
        task.asset_ids = [allowed.id]
    tasks[0].asset_ids = [hidden.id]
    tasks[1].asset_snapshot = [{"id": hidden.id}]
    tasks[2].findings = [{"asset_id": hidden.id}]
    rows[3].asset_snapshot = [{"id": hidden.id}]
    rows[4].finding_snapshot = [{"asset_id": hidden.id}]
    tasks[6].asset_ids = []
    tasks[7].asset_ids = []
    rows[7].finding_snapshot = [{"asset_id": allowed.id}]
    rows[8].asset_snapshot = [{"id": allowed.id, "name": "Visible server", "host": allowed.host}]
    session.add_all(tasks)
    session.flush()
    session.add_all([*rows, _finding(tasks[5], hidden, "test", "high", "confirmed", now)])
    visible = {allowed.id}
    session.commit()
    session.expunge_all()
    selects.clear()
    assert {r.id for r in reports.list_reports(session, visible)} == {str(i) for i in range(7, 50)}
    assert len(selects) <= 3
    assert not any("file_content" in sql or "execution_log" in sql for sql in selects)
    selects.clear()
    assert reports.list_reports(session, set()) == []
    assert not selects
    assert len(reports.list_reports(session)) == 50
    assert len(selects) == 1
    selects.clear()
    page = reports.report_page(session, visible, offset=10, limit=10)
    assert len(selects) <= 4
    assert page.total == page.summary["total"] == 43
    assert len(page.items) == 10
    assert [asset["id"] for asset in page.assets] == list(visible)
    assert not any("file_content" in sql or "execution_log" in sql for sql in selects)
    filtered = reports.report_page(session, visible, offset=0, limit=10, q="visible")
    assert [row.id for row in filtered.items] == ["8"]
    assert filtered.summary == page.summary
    assert reports.report_page(session, visible, offset=0, limit=10, asset_id=hidden.id).total == 0


def _alert_history(session: Session, asset_id: str, now: datetime) -> None:
    session.add(DiagnosticJob(
        id="job", asset_id=asset_id, alert_id="0", status="running", trigger_type="manual",
        operator="tester", reason="test", cancellation_requested_at=now,
    ))
    for key, status in [("a", "failed"), ("b", "completed")]:
        session.add(RootCauseAnalysis(
            id=key, alert_id="0", asset_id=asset_id, status=status, trigger_type="automatic",
            policy_version="1", summary="", operator="system", trace_id=key, started_at=now,
        ))
    for event in ["ingested", "duplicate", "status", "reopened"]:
        entry = AlertTimeline(
            alert_id="0", event_type=event, status="open", note="", operator="test", trace_id=event,
        )
        session.add(entry)
    session.flush()
    for key, cycle in [("current", str(entry.id)), ("previous", "initial")]:
        session.add(RecoveryVerification(
            id=key, alert_id="0", asset_id=asset_id, kind="monitor", config_snapshot={"alert_cycle_id": cycle},
            observation_minutes=1, max_gap_seconds=30, status="verified", operator="test", reason="test",
            started_at=now, deadline_at=now,
        ))
    session.flush()
    for key, status in [("1", "retry"), ("2", "sent")]:
        session.add(AlertNotification(
            id=key, dedupe_key=key, alert_id="0", analysis_id="b", kind="diagnostic_result",
            status=status, subject="test", body="body", created_at=now, acknowledged_at=now if key == "2" else None,
        ))
        session.add(RecoveryEvaluation(
            id=key, verification_id="current", outcome="verified", reason_code="test", summary="test",
            operator="test", trace_id=key, evaluated_at=now, evidence=[],
        ))


@pytest.mark.parametrize("size", [1, 20, 50])
def test_alert_page_bounded_reads_and_detail_parity(
    database_session: Session, selects: list[str], size: int,
) -> None:
    session = database_session
    asset = _asset("allowed", "192.0.2.14")
    hidden = _asset("hidden", "192.0.2.15")
    connector = AlertConnector(
        id="con", name="test", source_type="generic", encrypted_secret=b"", nonce=b"",
        key_version="1", secret_hint="", operator="test",
    )
    session.add_all([asset, hidden, connector])
    session.flush()
    for i in range(size + 1):
        owner = asset if i < size else hidden
        session.add(Alert(
            id=str(i), connector_id="con", external_id=str(i), title="test", description="notice",
            severity="high", status="open", asset_id=owner.id, asset_name=owner.name, sanitized_payload={},
        ))
    session.flush()
    _alert_history(session, asset.id, datetime.now(timezone.utc))
    visible = {asset.id}
    # Keep the pending notification invisible to the delivery worker.
    session.flush()
    session.expunge_all()
    selects.clear()
    result = alerts.list_alerts(session, None, None, None, None, None, 0, size, visible)
    assert result["total"] == size
    assert result["summary"] == {"open": size, "urgent": size, "pending_rca": size - 1, "linked": 0}
    assert len(selects) <= 7
    assert {row["id"] for row in result["items"]} == {str(i) for i in range(size)}
    item = next(row for row in result["items"] if row["id"] == "0")
    assert item["latest_analysis"]["id"] == "b"
    assert item["latest_job"]["display_status"] == "cancelling"
    assert item["latest_recovery"]["id"] == "current"
    assert item["latest_recovery"]["last_evaluation"]["id"] == "2"
    assert item["notification_summary"]["latest_diagnostic"]["id"] == "2"
    assert item["notification_summary"]["diagnostic_results"] == 2
    assert item["notification_summary"]["pending"] == 1
    assert item["occurrence_count"] == 3
    assert item == alerts.serialize(session, alerts.get_alert(session, "0"))
    session.expunge_all()
    selects.clear()
    summary = alerts.list_alerts(session, None, None, None, None, None, 0, size, visible, summary_only=True)
    assert len(selects) == 3
    assert summary["summary"] == result["summary"]
    compact = next(row for row in summary["items"] if row["id"] == "0")
    assert compact["latest_job"]["display_status"] == "cancelling"
    assert compact["latest_analysis"] == {"status": "completed", "error_code": None}
    assert [row["id"] for row in summary["items"]] == [row["id"] for row in result["items"]]
    assert not any("sanitized_payload" in sql or "evidence" in sql or "encrypted_secret" in sql for sql in selects)
    assert not any("payload" in row or "notification_summary" in row for row in summary["items"])


def test_paging_is_opt_in_and_validated(client: TestClient) -> None:
    assert client.get("/api/v1/reports").json() == []
    page = client.get("/api/v1/reports?offset=0&limit=10").json()
    assert page["items"] == [] and page["total"] == 0
    assert client.get("/api/v1/reports?offset=0").json() == page
    assert client.get("/api/v1/reports?limit=0").status_code == 422
    assert client.get("/api/v1/reports?limit=101").status_code == 422
    assert client.get("/api/v1/reports?limit=10&offset=-1").status_code == 422
    assert client.get("/api/v1/alerts?summary_only=true").json()["items"] == []
