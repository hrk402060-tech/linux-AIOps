from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from src.models.incident import Incident
from src.schemas.dashboard import DashboardAttentionItem
from src.schemas.incident import IncidentResponse
from test_incident_tickets import _incident


def test_incident_time_across_the_queue_detail_and_list(client: TestClient, database_session: Session) -> None:
    identifier = _incident(client)["id"]
    row = database_session.get(Incident, identifier)
    assert row is not None
    created = datetime(2026, 12, 29, 15, 55, tzinfo=timezone.utc)
    changed = created + timedelta(minutes=10)
    row.created_at, row.updated_at = created, changed
    database_session.commit()

    for path, key in (
        ("/api/v1/dashboard", "attention_items"),
        ("/api/v1/dashboard?section=operations", "attention_items"),
        ("/api/v1/dashboard/attention?kind=incident", "items"),
    ):
        entry = client.get(path).json()[key][0]
        assert entry["id"] == identifier
        occurred = datetime.fromisoformat(entry["occurred_at"])
        assert occurred == changed
        assert occurred.astimezone(ZoneInfo("Asia/Shanghai")).isoformat() == "2026-12-30T00:05:00+08:00"
    for item in (client.get("/api/v1/incidents").json()["items"][0], client.get(f"/api/v1/incidents/{identifier}").json()):
        assert datetime.fromisoformat(item["created_at"]) == created
        assert datetime.fromisoformat(item["updated_at"]) == changed
        assert item["closed_at"] is None and item["resolved_at"] is None


def test_timeline_and_ticket_system_times_have_an_offset(client: TestClient) -> None:
    incident = _incident(client)
    path = f"/api/v1/incidents/{incident['id']}"
    ticket = client.post(f"{path}/tickets", json={"title": "SLA", "description": "Check"}).json()
    times = [incident["created_at"], ticket["created_at"], ticket["updated_at"]]
    times.extend(event["created_at"] for event in client.get(f"{path}/timeline").json())
    assert all(datetime.fromisoformat(value).utcoffset() == timedelta(0) for value in times)
    for status in ("acknowledged", "in_progress", "resolved", "closed"):
        response = client.patch(f"{path}/status", json={"status": status, "note": "test"})
        assert response.status_code == 200
    for field in ("resolved_at", "closed_at"):
        assert datetime.fromisoformat(response.json()[field]).utcoffset() == timedelta(0)


def test_preserve_explicit_management_offsets_and_missing_time() -> None:
    timestamp = "2026-12-29T22:00:00-04:00"
    item = dict(id="1", severity="medium", title="sample", status="open", asset_id="a", asset_name="host")
    entry = DashboardAttentionItem(**item, kind="incident", detail="", occurred_at=timestamp, target="incidents")
    assert entry.model_dump(mode="json")["occurred_at"] == timestamp
    assert DashboardAttentionItem.model_validate({**entry.model_dump(), "occurred_at": None}).occurred_at is None
    incident = IncidentResponse(
        **item, description="", alert_id=None, task_id=None, operator="admin", trace_id="trace",
        created_at=timestamp, updated_at=timestamp, resolved_at=None, closed_at=None,
    )
    assert incident.model_dump(mode="json")["created_at"] == timestamp
