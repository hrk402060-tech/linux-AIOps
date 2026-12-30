from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
import pytest

from src.models.incident import Incident, IncidentTicket
from src.services import incidents


def _incident(client: TestClient) -> dict:
    asset = client.post(
        "/api/v1/assets",
        json={"name": "ticket-node", "host": "192.0.2.50", "os_family": "openeuler"},
    ).json()
    incident = client.post(
        "/api/v1/incidents",
        json={
            "title": "支付接口异常",
            "description": "需要人工排查并跟踪修复",
            "severity": "high",
            "asset_id": asset["id"],
        },
    ).json()
    return incident


def test_stale_confirmation_cannot_revert_an_incident(client: TestClient) -> None:
    identifier = _incident(client)["id"]
    factory = client.app.state.session_factory
    with factory() as first, factory() as second:
        stale = first.get(Incident, identifier)
        incidents.update_status(second, identifier, "acknowledged", "", "worker")
        incidents.update_status(second, identifier, "in_progress", "", "worker")
        assert stale.status == "open"
        with pytest.raises(incidents.IncidentConflictError):
            incidents.update_status(first, identifier, "acknowledged", "", "late")
    with factory() as check:
        assert check.get(Incident, identifier).status == "in_progress"
        assert len(incidents.list_timeline(check, identifier)) == 3


def test_old_start_action_cannot_reopen_an_already_resolved_ticket(client: TestClient) -> None:
    path = f"/api/v1/incidents/{_incident(client)['id']}/tickets"
    first = client.post(path, json={"title": "SLA", "description": "test"}).json()
    update = f"/api/v1/incidents/tickets/{first['id']}/status"
    action = {
        "status": "in_progress", "expected_status": first["status"],
        "expected_updated_at": first["updated_at"],
    }
    assert client.patch(update, json=action).status_code == 200
    resolved = client.patch(update, json={"status": "resolved"}).json()
    assert client.patch(update, json=action).status_code == 409
    assert client.patch(update, json={**action, "expected_status": "resolved"}).status_code == 409
    assert client.get(path).json()[0]["status"] == "resolved"
    assert client.patch(update, json={
        **action, "expected_status": "resolved", "expected_updated_at": resolved["updated_at"],
    }).status_code == 200


def test_ticket_offset_reopen_and_close(client: TestClient) -> None:
    path = f"/api/v1/incidents/{_incident(client)['id']}/tickets"
    data = {"title": "SLA", "description": "test", "due_at": "2025-01-01T01:30:00"}
    assert client.post(path, json=data).status_code == 422
    created = client.post(path, json={**data, "due_at": data["due_at"] + "+08:00"}).json()
    assert datetime.fromisoformat(created["due_at"]) == datetime(2024, 12, 31, 17, 30, tzinfo=timezone.utc)
    update = f"/api/v1/incidents/tickets/{created['id']}/status"
    assert client.patch(update, json={"status": "resolved"}).status_code == 409
    with client.app.state.session_factory() as session:
        ticket = session.get(IncidentTicket, created["id"])
        ticket.status = "resolved"
        ticket.resolved_at = ticket.due_at - timedelta(minutes=1)
        session.commit()
    assert client.get(path).json()[0]["sla_status"] == "met"
    reopened = client.patch(update, json={"status": "in_progress"}).json()
    assert reopened["sla_status"] == "breached"
    assert reopened["resolved_at"] is None
    resolved = client.patch(update, json={"status": "resolved"}).json()
    closed = client.patch(update, json={"status": "closed"}).json()
    assert closed["resolved_at"] == resolved["resolved_at"] is not None
    assert closed["closed_at"] is not None and closed["sla_status"] == "breached"


def test_incident_ticket_lifecycle_and_sla(client: TestClient) -> None:
    incident = _incident(client)
    due_at = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    created = client.post(
        f"/api/v1/incidents/{incident['id']}/tickets",
        json={
            "title": "排查支付服务",
            "description": "确认进程和依赖状态",
            "priority": "high",
            "due_at": due_at,
        },
    )
    assert created.status_code == 201
    ticket = created.json()
    assert ticket["status"] == "open"
    assert ticket["sla_status"] == "on_track"

    listed = client.get(f"/api/v1/incidents/{incident['id']}/tickets")
    assert listed.status_code == 200
    assert listed.json()[0]["id"] == ticket["id"]

    progressed = client.patch(
        f"/api/v1/incidents/tickets/{ticket['id']}/status",
        json={"status": "in_progress", "note": "已开始排查"},
    )
    assert progressed.status_code == 200
    assert progressed.json()["status"] == "in_progress"

    invalid = client.patch(
        f"/api/v1/incidents/tickets/{ticket['id']}/status",
        json={"status": "open", "note": "不允许回退"},
    )
    assert invalid.status_code == 409
