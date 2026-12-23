from datetime import datetime, timezone

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import Session

from src.models.alert import Alert
from src.models.asset_access import UserAssetAccess
from src.models.auth import User
from src.models.monitoring import MonitoringEvent
from src.models.security_event import EventDisposition
from src.services.auth import password_hash
from test_user_asset_access import grant_features


def test_events_require_authentication(client: TestClient) -> None:
    assert client.get('/api/v1/events', headers={'Authorization': 'Bearer wrong'}).status_code == 401


def test_legacy_event_access_respects_grants_before_count_and_history(
    client: TestClient, database_session: Session,
) -> None:
    # Existing users from before feature management may access this legacy API.
    password = "Event-Scope-2026!"
    user = User(id="legacy", username="legacy", role="operator", password_hash=password_hash.hash(password))
    database_session.add(user)
    ids = []
    for i in range(2):
        asset_id = client.post("/api/v1/assets", json={
            "name": f"event-node-{i}", "host": f"192.0.2.{90 + i}", "os_family": "ubuntu",
            "environment": "test", "credential_id": None, "labels": [],
        }).json()["id"]
        ids.append(asset_id)
        database_session.add_all([
            MonitoringEvent(id=str(i), asset_id=asset_id, asset_name=f"node-{i}", metric="cpu",
                            event_type="triggered", value=95, threshold=80, message=f"node-{i} busy"),
            EventDisposition(event_id=f"monitoring:{i}", status="in_progress",
                             operator="admin", reason=f"Checked node {i}"),
        ])
    grant = UserAssetAccess(user_id=user.id, asset_id=ids[0])
    database_session.add(grant)
    database_session.commit()
    assert client.get("/api/v1/events").json()["total"] == 2
    client.headers.pop("Authorization")
    assert client.post("/api/v1/auth/login", json={
        "username": user.username, "password": password,
    }).status_code == 200
    listing = client.get("/api/v1/events?page_size=1").json()
    assert listing["total"] == 1 and listing["items"][0]["asset_id"] == ids[0]
    assert client.get(f"/api/v1/events?asset_id={ids[1]}").json()["total"] == 0
    assert len(client.get("/api/v1/events/monitoring:0/audit").json()) == 1
    assert client.get("/api/v1/events/monitoring:1/audit").json() == []
    assert client.post("/api/v1/events/monitoring:1/disposition", json={
        "status": "closed", "reason": "Checked",
    }).status_code == 404
    grant.can_view = False
    database_session.commit()
    assert client.get("/api/v1/events").json()["total"] == 0
    assert client.get("/api/v1/events/monitoring:0/audit").json() == []
    grant_features(client, {"id": user.id}, ["alerts:read"])
    assert client.get("/api/v1/events").status_code == 403
    assert client.get("/api/v1/events/monitoring:0/audit").status_code == 403


@pytest.mark.parametrize('alert_status', ['open', 'resolved', 'closed'])
def test_manual_alert_state_does_not_prove_recovery(
    client: TestClient, database_session: Session, alert_status: str,
) -> None:
    asset = client.post('/api/v1/assets', json={
        'name': 'manual-alert-node', 'host': '192.0.2.91', 'ssh_port': 22,
        'os_family': 'ubuntu', 'environment': 'test', 'group_name': 'events',
        'credential_id': None, 'labels': [],
    }).json()
    connector = client.post('/api/v1/alert-connectors', json={
        'name': 'manual-recovery-test', 'source_type': 'prometheus',
    }).json()
    database_session.add(Alert(
        id='manual-alert', connector_id=connector['id'], external_id='external-1',
        title='Manually handled alert', description='No recovery evidence',
        severity='high', status=alert_status, asset_id=asset['id'],
        asset_name=asset['name'], sanitized_payload={},
    ))
    database_session.commit()
    listing = client.get('/api/v1/events?source=alert').json()
    assert listing['total'] == 1
    assert listing['items'][0]['recovered'] is False


def test_empty_events_and_unknown_disposition(client: TestClient) -> None:
    assert client.get('/api/v1/events').json() == {'items': [], 'total': 0}
    response = client.post('/api/v1/events/missing/disposition', json={
        'status': 'closed', 'reason': 'reviewed evidence', 'operator': 'admin',
    })
    assert response.status_code == 404


def test_legacy_event_and_history_are_utc_at_platform_day_boundary(
    client: TestClient, database_session: Session,
) -> None:
    asset = client.post("/api/v1/assets", json={
        "name": "time-node", "host": "192.0.2.92", "os_family": "ubuntu",
        "environment": "test", "credential_id": None, "labels": [],
    }).json()
    stamp = datetime(2026, 12, 21, 16, 0)
    database_session.add_all([
        MonitoringEvent(id="boundary", asset_id=asset["id"], asset_name="time-node",
                        metric="cpu", event_type="triggered", value=95, threshold=80,
                        message="busy", occurred_at=stamp),
        EventDisposition(event_id="monitoring:boundary", status="closed", operator="admin",
                         reason="checked", created_at=stamp),
    ])
    database_session.commit()
    boundary = "2026-12-22T00:00:00+08:00"
    result = client.get("/api/v1/events", params={"since": boundary, "until": boundary}).json()
    assert result["total"] == 1
    expected = stamp.replace(tzinfo=timezone.utc)
    assert datetime.fromisoformat(result["items"][0]["occurred_at"]) == expected
    history = client.get("/api/v1/events/monitoring:boundary/audit").json()
    assert datetime.fromisoformat(history[0]["created_at"]) == expected


def test_monitoring_event_can_be_filtered_disposed_and_audited(
    client: TestClient, database_session
) -> None:
    asset = client.post('/api/v1/assets', json={
        'name': 'event-node', 'host': '192.0.2.90', 'ssh_port': 22,
        'os_family': 'openeuler', 'environment': 'production',
        'group_name': 'events', 'credential_id': None, 'labels': [],
    }).json()
    event = MonitoringEvent(
        id='event-1', asset_id=asset['id'], asset_name=asset['name'],
        metric='cpu_percent', event_type='triggered', value=95, threshold=85,
        message='CPU sustained threshold exceeded',
    )
    database_session.add(event)
    database_session.commit()

    listing = client.get(
        f"/api/v1/events?asset_id={asset['id']}&source=monitoring&severity=medium"
    ).json()
    assert listing['total'] == 1
    event_id = listing['items'][0]['id']
    changed = client.post(f'/api/v1/events/{event_id}/disposition', json={
        'status': 'in_progress', 'reason': 'Assigned to platform operations',
        'operator': 'admin',
    })
    assert changed.status_code == 200
    assert client.get('/api/v1/events?status=in_progress').json()['total'] == 1
    audit = client.get(f'/api/v1/events/{event_id}/audit').json()
    assert audit[0]['reason'] == 'Assigned to platform operations'
