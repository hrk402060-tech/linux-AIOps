from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient
from paramiko import AuthenticationException, SSHException
import pytest
from sqlalchemy.orm import Session

from src.models.asset import Asset, AssetStatus
from src.services import monitor_collector
from src.services.scan_engine import ScanCollectionError
from test_monitoring_api import METRICS, _asset


@pytest.mark.parametrize("error,kind", [
    (AuthenticationException("private-marker"), "authentication"),
    (ValueError("private-marker"), "authentication"),
    (SSHException("private-marker"), "ssh"),
])
def test_rejected_session_is_not_an_outage(
    client: TestClient, database_session: Session, error: Exception, kind: str,
) -> None:
    identifier = _asset(client)
    url = f"/api/v1/monitoring/assets/{identifier}"
    assert client.patch(f"{url}/policy", json={"duration_minutes": 0}).is_success
    with patch("src.services.scan_engine.open_client", side_effect=error):
        response = client.post(f"{url}/collect")
    assert response.json()["status"] == "failed"
    assert "private-marker" not in response.text
    assert database_session.get(Asset, identifier).status == AssetStatus.UNKNOWN
    assert client.get("/api/v1/monitoring/overview").json()["summary"]["offline"] == 0
    assert client.get("/api/v1/monitoring/summary").json()["assets"]["unknown"] == 1
    assert client.get("/api/v1/monitoring/fleet").json()["assets"][0]["failure_kind"] == kind
    assert client.get("/api/v1/monitoring/events").json() == []
    assert client.get("/api/v1/alerts").json()["total"] == 0


@pytest.mark.parametrize("error", [
    ScanCollectionError("只读采集命令失败：private-marker"), TimeoutError("private-marker"),
    EOFError("private-marker"), SSHException("private-marker"),
])
def test_error_after_connection_cannot_trigger_offline(client: TestClient, error: Exception) -> None:
    url = f"/api/v1/monitoring/assets/{_asset(client)}"
    assert client.patch(f"{url}/policy", json={"duration_minutes": 0}).is_success
    with patch.object(monitor_collector, "_connect") as connect, patch.object(
        monitor_collector, "_execute", side_effect=error,
    ):
        response = client.post(f"{url}/collect")
    connect.return_value.close.assert_called_once()
    assert response.json()["status"] == "failed"
    assert "private-marker" not in response.text
    assert client.get("/api/v1/monitoring/events").json() == []
    assert client.get("/api/v1/monitoring/fleet").json()["assets"][0]["failure_kind"] == "collection"


def test_unknown_breaks_pending_outage_without_resolving_open_alert(client: TestClient) -> None:
    url = f"/api/v1/monitoring/assets/{_asset(client)}"
    assert client.patch(f"{url}/policy", json={"duration_minutes": 5}).is_success
    start = datetime.now(timezone.utc) - timedelta(minutes=12)
    with patch("src.services.scan_engine.open_client", side_effect=[
        TimeoutError(), AuthenticationException(), ConnectionRefusedError(),
        TimeoutError(), AuthenticationException(),
    ]):
        for minute, status, count in [
            (0, "offline", 0), (4, "failed", 0), (5, "offline", 0),
            (10, "offline", 1), (11, "failed", 1),
        ]:
            with patch("src.services.monitoring._now", return_value=start + timedelta(minutes=minute)):
                assert client.post(f"{url}/collect").json()["status"] == status
            assert len(client.get("/api/v1/monitoring/events").json()) == count
    assert client.get("/api/v1/alerts").json()["items"][0]["status"] == "open"
    with patch.object(monitor_collector, "collect_metrics", return_value=METRICS):
        assert client.post(f"{url}/collect").json()["status"] == "online"
    assert client.get("/api/v1/alerts").json()["items"][0]["status"] == "resolved"


def test_policy_patch_normalizes_times_and_rejects_partial_windows(client: TestClient) -> None:
    url = f"/api/v1/monitoring/assets/{_asset(client)}/policy"
    start, end = "2026-12-13T08:00:00+08:00", "2026-12-13T01:00:00"
    assert client.patch(url, json={"maintenance_start": start}).status_code == 400
    saved = client.patch(url, json={"maintenance_start": start, "maintenance_end": end})
    assert saved.is_success
    policy = client.get("/api/v1/monitoring/fleet").json()["assets"][0]["policy"]
    assert datetime.fromisoformat(policy["maintenance_start"]) == datetime.fromisoformat(start)
    assert datetime.fromisoformat(policy["maintenance_end"]) == datetime.fromisoformat(end + "Z")
    assert client.patch(url, json={"maintenance_end": None}).status_code == 400
    assert client.patch(url, json={"maintenance_end": start}).status_code == 400
    assert client.patch(url, json={"maintenance_end": "2026-12-13T02:00:00Z"}).is_success
    cleared = client.patch(url, json={"maintenance_start": None, "maintenance_end": None})
    assert cleared.is_success
    assert cleared.json()["maintenance_start"] is cleared.json()["maintenance_end"] is None
