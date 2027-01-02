from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.models.alert import Alert, AlertTimeline
from src.services.alert_payloads import AlertPayloadError, normalize_payload
from src.services.alert_security import sign_request


@pytest.mark.parametrize("bad", [None, "0", "OK", True, {}, [], 1])
def test_invalid_status_does_not_turn_into_an_incident(bad: object) -> None:
    with pytest.raises(AlertPayloadError):
        normalize_payload("zabbix", {
            "eventid": "717", "host": "192.0.2.171", "source_status": bad,
        })


def test_zabbix_recovery_matches_original_event_and_checks_nonce(
    client: TestClient, database_session: Session,
) -> None:
    asset = client.post("/api/v1/assets", json={
        "name": "test-zabbix-host", "host": "192.0.2.171", "os_family": "ubuntu", "environment": "test",
    })
    assert asset.status_code == 201
    connector = client.post("/api/v1/alert-connectors", json={
        "name": "Test Zabbix", "source_type": "zabbix",
    }).json()
    url = f"/api/v1/alert-ingest/{connector['id']}"
    event = {"eventid": "9876543210987654321", "host": "192.0.2.171", "name": "主机内存", "severity": "4"}
    resolved = {**event, "source_status": "resolved"}
    raw, headers = sign_request(connector["secret"], resolved)
    assert client.post(url, content=raw, headers=headers).status_code == 404
    raw, headers = sign_request(connector["secret"], event)
    created = client.post(url, content=raw, headers=headers)
    assert created.status_code == 201
    raw, headers = sign_request(connector["secret"], resolved)
    received = client.post(url, content=raw, headers=headers)
    assert received.status_code == 200
    assert received.json()["id"] == created.json()["id"]
    assert received.json()["status"] == "open"
    assert client.post(url, content=raw, headers=headers).status_code == 409
    assert database_session.scalar(select(func.count()).select_from(Alert)) == 1
    assert database_session.scalar(select(func.count()).select_from(AlertTimeline).where(
        AlertTimeline.alert_id == created.json()["id"], AlertTimeline.event_type == "source_resolved",
    )) == 1
