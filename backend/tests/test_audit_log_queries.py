from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import event, insert
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.models.alert import Alert, AlertTimeline
from src.models.alert_notification import AlertNotification, AlertNotificationAudit
from src.models.asset_access import UserAccessAudit, UserAssetAccess
from src.models.auth import LoginAudit, User
from src.models.cmdb import CmdbChangeAudit, CmdbServiceAsset
from src.models.diagnostic_grant import DiagnosticGrantAudit
from src.models.kubernetes_cluster import KubernetesClusterAudit
from src.models.monitoring import MonitoringEvent
from src.models.report import ScanReport
from src.models.scan_task import ScanStatus, ScanTask, ScanType
from src.models.security_event import EventDisposition
from src.models.ssh_host_key_audit import SshHostKeyAudit
from src.models.vulnerability import VulnerabilityCase
from src.routes.audit_log import read_audit_log


FIRST = datetime(2026, 12, 21, 16, 15, tzinfo=timezone.utc)
ADMIN = AuthPrincipal("admin", "admin", "admin", "session")
SOURCES = {
    "ssh_host_key": (SshHostKeyAudit, "operator", "occurred_at", {
        "asset_id": "a", "asset_name": "server", "host": "192.0.2.1", "port": 22,
        "action": "confirmed", "fingerprint": "fp", "key_type": "ssh-ed25519", "detail": "confirmed",
    }),
    "user_management": (UserAccessAudit, "operator_username", "occurred_at", {
        "user_id": "uid", "username": "user", "action": "user_updated", "reason": "role",
    }),
    "diagnostic_authorization": (DiagnosticGrantAudit, "operator", "created_at", {
        "asset_id": "a", "action": "allowed", "reason": "readonly", "revision": 1,
    }),
    "recovery_verification": (AlertTimeline, "operator", "created_at", {
        "alert_id": "alert", "event_type": "recovery_started", "status": "running",
        "note": "probe", "trace_id": "trace",
    }),
    "kubernetes_cluster": (KubernetesClusterAudit, "actor", "created_at", {
        "cluster_id": "cluster", "action": "listed", "outcome": "ok", "detail": "not-for-display",
    }),
}


def _read(session: Session, **options: Any) -> dict[str, Any]:
    return read_audit_log(session=session, **({
        "principal": ADMIN, "client_ip": None, "failure_reason": None,
        "page": 1, "page_size": 20,
    } | options))


def _populate(session: Session, source: str) -> None:
    model, operator, occurred, extra = SOURCES[source]
    session.execute(insert(model), [
        {**extra, "id": i + 1 if model == AlertTimeline else f"e-{i:03}",
         occurred: FIRST + timedelta(seconds=i),
         operator: "唯一_%Tester" if i == 0 else "其他ABTester"}
        for i in range(501)
    ])
    session.commit()


@pytest.mark.parametrize("source", SOURCES)
def test_no_cutoff_before_source_filter_and_pagination(database_session: Session, source: str) -> None:
    _populate(database_session, source)
    last = _read(database_session, source=source, page=26)
    earliest = _read(database_session, source=source, since=FIRST, until=FIRST)
    unique = _read(database_session, source=source, operator=" 唯一_%TESTER ")
    print(source, last["total"], earliest["total"], unique["total"])
    assert last["total"] == 501
    assert earliest["total"] == unique["total"] == 1
    assert earliest["items"] == unique["items"] == last["items"]
    assert last["items"][0]["occurred_at"] == FIRST
    assert _read(database_session, source=source, operator="_%")["total"] == 1
    assert "not-for-display" not in str(last)
    beyond = _read(database_session, source=source, page=27)
    assert beyond["total"] == 501 and beyond["items"] == []


def _report(index: int) -> ScanReport:
    return ScanReport(
        id=f"report-{index}", scan_task_id=f"task-{index}", scan_task_name="scan",
        format="pdf", status="completed", asset_snapshot=[{"id": "a"}],
        finding_snapshot=[], vulnerability_summary={}, generated_by="user",
        file_content=b"private-pdf", audit_history=[
            {"operator": "user", "action": action, "detail": "test",
             "occurred_at": FIRST.isoformat()}
            for action in ("created", "generated")
        ],
    )


def test_report_source_is_scoped_and_bounded_in_sql(database_session: Session) -> None:
    _populate(database_session, "ssh_host_key")
    database_session.add_all(_report(i) for i in range(40))
    database_session.commit()
    sql: list[tuple[str, Any]] = []
    conn = database_session.connection()

    def capture(_conn: Any, _cursor: Any, text: str, params: Any, *_: Any) -> None:
        sql.append((text, params))

    event.listen(conn, "before_cursor_execute", capture)
    try:
        result = _read(database_session, source="report", operator="absent")
    finally:
        event.remove(conn, "before_cursor_execute", capture)
    assert result["total"] == 0 and not result["items"]
    transferred = sum(len(conn.exec_driver_sql(text, args).all()) for text, args in sql)
    unlimited = sum("LIMIT" not in text.upper() for text, _ in sql)
    print("queries", len(sql), "no limit", unlimited, "result rows", transferred)
    assert len(sql) == 1 and unlimited == 0 and transferred == 1
    text = sql[0][0].lower()
    assert "scan_reports" in text and "ssh_host_key_audits" not in text
    assert "file_content" not in text and "finding_snapshot" not in text
    assert "absent" not in text and "where" in text


def test_equal_timestamps_have_stable_pages_and_global_authentication_totals(
    database_session: Session,
) -> None:
    database_session.add_all(_report(i) for i in range(4))
    for i, reason in enumerate(["ok", "invalid_mfa", "locked"]):
        database_session.add(LoginAudit(
            username="login", reason=reason, success=i == 0, occurred_at=FIRST,
        ))
    database_session.commit()
    results = [_read(database_session, page=page, page_size=3) for page in range(1, 6)]
    for result in results:
        assert result["total"] == 11
        assert result["summary"] == {
            "authentication_total": 3, "login_succeeded": 1, "login_failed": 2,
            "locked": 1, "mfa_failed": 1,
        }
    rows = [row for result in results for row in result["items"]]
    assert len({row["id"] for row in rows}) == 11
    assert rows == _read(database_session, page_size=100)["items"]
    assert all(row["occurred_at"] == FIRST for row in rows)
    assert results[-1]["items"] == []


def test_history_utc_range_handles_microseconds_and_offset(database_session: Session) -> None:
    row = _report(1)
    row.audit_history = [
        {"action": "created", "operator": "员工", "occurred_at": stamp}
        for stamp in ("2026-12-22T00:15:00+08:00", "2026-12-22T15:59:59.999999Z",
                      "2026-12-22T16:00:00Z")
    ]
    database_session.add_all([row, VulnerabilityCase(
        id="vuln", asset_id="a", asset_name="asset", cve_id="CVE-x",
        audit_history=[{"operator": "员工", "status": "open", "occurred_at": FIRST.isoformat()}],
    )])
    database_session.commit()
    since = datetime.fromisoformat("2026-12-22T00:00:00+08:00")
    until = since + timedelta(days=1, microseconds=-1)
    result = _read(database_session, since=since, until=until, operator="员工")
    assert result["total"] == 3
    assert result["items"][0]["occurred_at"] == until
    assert {r["id"] for r in result["items"]} == {
        "report:report-1:0", "report:report-1:1", "vulnerability:vuln:0",
    }
    assert all(row["occurred_at"].utcoffset() == timedelta() for row in result["items"])


def test_operator_search_preserves_unicode_and_literal_characters(database_session: Session) -> None:
    for name in ("Émilie", "Straße", "Вера", "foo/%_bar", "foo/xyzbar"):
        database_session.add(LoginAudit(username=name, success=True, reason="ok", occurred_at=FIRST))
    database_session.commit()
    for query in ("éMILIE", "STRASSE", "ВЕРА", "/%_"):
        assert _read(database_session, source="authentication", operator=query)["total"] == 1


def test_legacy_history_without_zone_is_utc(database_session: Session) -> None:
    row = _report(3)
    row.audit_history = [{"action": "created", "occurred_at": "2026-12-21T16:15:00"}, {"action": "generated"}]
    database_session.add(row)
    database_session.commit()
    result = _read(database_session, source="report", since=FIRST, until=FIRST)
    assert result["total"] == 1
    assert result["items"][0]["action"] == "created"
    unfiltered = _read(database_session, source="report")
    assert unfiltered["total"] == 2
    assert unfiltered["items"][-1]["occurred_at"] == datetime.min.replace(tzinfo=timezone.utc)


def _restricted_account(session: Session) -> AuthPrincipal:
    session.add_all([
        User(id="uid", username="account", password_hash="unused", role="auditor"),
        UserAssetAccess(user_id="uid", asset_id="a", can_view=True),
        UserAssetAccess(user_id="uid", asset_id="b", can_view=False),
    ])
    return AuthPrincipal("account", "auditor", "uid", "session")


def test_asset_scope_precedes_totals_and_includes_indirect_events(database_session: Session) -> None:
    principal = _restricted_account(database_session)
    for asset in ("a", "b"):
        database_session.add_all([
            Alert(id=asset, connector_id="connector", external_id=asset, title="issue",
                  description="details", severity="high", status="open", asset_id=asset,
                  asset_name=asset, sanitized_payload={}),
            AlertTimeline(alert_id=asset, operator="user", event_type="recovery_started",
                          note="checking", trace_id="trace", status="open"),
            AlertNotification(id=asset, dedupe_key=asset, alert_id=asset, kind="email",
                              status="sent", subject="alert", body="sent"),
            AlertNotificationAudit(id=asset, notification_id=asset, action="sent",
                                   operator="user", detail="sent"),
            MonitoringEvent(id=asset, asset_id=asset, asset_name=asset, metric="load",
                            event_type="triggered", value=2, threshold=1, message="load"),
            VulnerabilityCase(id=asset, asset_id=asset, asset_name=asset, cve_id="CVE-x",
                              audit_history=[{"status": "open", "occurred_at": FIRST.isoformat()}]),
            SshHostKeyAudit(id=asset, asset_id=asset, asset_name=asset, host="192.0.2.1",
                            port=22, action="confirmed", fingerprint="fp", key_type="ssh-ed25519",
                            operator="user", detail="confirmed"),
        ])
        for prefix in ("monitoring:", "alert:", "vulnerability:", "scan:task:"):
            database_session.add(EventDisposition(
                event_id=prefix + asset, status="closed", operator="user", reason="resolved",
            ))
    database_session.add_all([
        EventDisposition(event_id="knowledge:sync", status="closed", operator="user", reason="ok"),
        EventDisposition(event_id="unknown:a", status="closed", operator="user", reason="unknown"),
        KubernetesClusterAudit(id="cluster", actor="user", **SOURCES["kubernetes_cluster"][3]),
    ])
    database_session.commit()
    for source in ("ssh_host_key", "recovery_verification", "alert_notification",
                   "vulnerability_disposition"):
        result = _read(database_session, source=source, principal=principal)
        assert result["total"] == 1
        assert result["items"][0]["target"].startswith("a")
    result = _read(database_session, source="event_disposition", principal=principal)
    assert {r["target"] for r in result["items"]} == {
        "monitoring:a", "alert:a", "vulnerability:a", "scan:task:a", "knowledge:sync",
    }
    assert _read(database_session, principal=principal)["total"] == 9
    emergency = AuthPrincipal("emergency", "admin", None, "break_glass")
    for auth in (principal, emergency):
        assert _read(database_session, source="kubernetes_cluster", principal=auth)["total"] == 0
    assert _read(database_session, source="kubernetes_cluster")["total"] == 1
    grant = database_session.query(UserAssetAccess).filter_by(asset_id="a").one()
    grant.can_view = False
    database_session.commit()
    assert _read(database_session, principal=principal)["total"] == 1


def test_report_audit_requires_every_asset_in_task_and_snapshot(database_session: Session) -> None:
    principal = _restricted_account(database_session)
    for i in range(5):
        task = ScanTask(
            id=f"task-{i}", name="scan", scan_type=ScanType.HOST_VULNERABILITY,
            status=ScanStatus.COMPLETED, asset_ids=["a", "b"] if i == 1 else ["a"],
            asset_snapshot=[{"id": "b"}] if i == 2 else [],
            findings=[{"asset_id": "b"}] if i == 3 else [],
        )
        report = _report(i)
        if i == 4:
            report.finding_snapshot = [{"asset_id": "b"}]
        database_session.add_all([task, report])
    database_session.commit()
    result = _read(database_session, source="report", principal=principal)
    assert result["total"] == 2
    assert {r["id"] for r in result["items"]} == {"report:report-0:0", "report:report-0:1"}
    assert _read(database_session, source="report")["total"] == 10


def test_cmdb_audit_scopes_historical_links_and_current_services(database_session: Session) -> None:
    principal = _restricted_account(database_session)
    for asset in ("a", "b"):
        database_session.add(CmdbServiceAsset(id=asset, service_id=asset, asset_id=asset))
        for entity in ("service", "service_asset"):
            database_session.add(CmdbChangeAudit(
                entity_type=entity, entity_id=asset, action="link", operator_username="ops",
                after_snapshot={"asset_id": asset} if entity == "service_asset" else None,
                trace_id=f"trace-{asset}",
            ))
    links = [("old", "a", None), ("changed", "b", "a"), ("unknown", None, None)]
    for key, before, after in links:
        database_session.add(CmdbChangeAudit(
            entity_type="service_asset", entity_id=key, action="unlink", operator_username="ops",
            before_snapshot={"asset_id": before} if before else None,
            after_snapshot={"asset_id": after} if after else None, trace_id=key,
        ))
    database_session.add(CmdbChangeAudit(
        entity_type="platform_setting", entity_id="system", action="update",
        operator_username="ops", trace_id="public",
    ))
    database_session.commit()
    result = _read(database_session, source="cmdb_change", principal=principal)
    assert result["total"] == 3
    assert {r["target"] for r in result["items"]} == {
        "service:a", "service_asset:a", "service_asset:old",
    }
    assert _read(database_session, source="cmdb_change")["total"] == 7
    nobody = AuthPrincipal("none", "auditor", "missing", "session")
    assert _read(database_session, source="cmdb_change", principal=nobody)["total"] == 0
    assert _read(database_session, source="platform_setting", principal=nobody)["total"] == 1
