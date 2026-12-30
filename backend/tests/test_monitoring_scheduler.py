import asyncio
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from src.models.asset import Asset
from src.models.credential import Credential, CredentialType
from src.models.monitoring import MonitoringSnapshot
from src.services import monitoring
from src.services.scheduler_health import SchedulerHealth
from test_monitoring_api import METRICS
from test_monitoring_fleet import make_asset


@pytest.fixture
def fleet(client: TestClient, database_session: Session) -> set[str]:
    vault = client.app.state.credential_vault
    identifier = str(uuid4())
    encrypted, nonce = vault.encrypt(str(uuid4()), identifier, "password")
    database_session.add(Credential(
        id=identifier, name="monitoring", credential_type=CredentialType.PASSWORD,
        username="monitor", encrypted_secret=encrypted, nonce=nonce, key_version=vault.key_version,
    ))
    database_session.flush()
    ids = {make_asset(database_session, name, credential_id=identifier).id for name in ("A", "B")}
    database_session.commit()
    return ids


async def _two_rounds(client: TestClient, health: SchedulerHealth | None = None) -> None:
    stop = asyncio.Event()
    rounds = 0

    def interval() -> int:
        nonlocal rounds
        rounds += 1
        if rounds > 2:
            stop.set()
        return 0

    await asyncio.wait_for(monitoring.run_scheduler(
        client.app.state.session_factory, client.app.state.credential_vault, interval, stop, health,
    ), timeout=5)


def test_scheduler_retries_after_asset_query_failure(
    client: TestClient, fleet: set[str], caplog: pytest.LogCaptureFixture,
) -> None:
    original = Session.scalars
    attempts = 0
    health = SchedulerHealth()

    def flaky(session: Session, statement: object) -> object:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OperationalError("private-marker", {}, RuntimeError("database unavailable"))
        return original(session, statement)

    with patch.object(Session, "scalars", flaky), patch.object(monitoring, "_collect_asset_by_id") as worker:
        asyncio.run(_two_rounds(client, health))
    assert attempts == 2
    assert {call.args[2] for call in worker.call_args_list} == fleet
    assert "OperationalError" in caplog.text and "private-marker" not in caplog.text
    state = health.snapshot()["monitoring"]
    assert state["status"] == "running"
    assert state["last_error_at"] and state["last_success_at"] >= state["last_error_at"]


def test_ssh_handshake_eof_is_closed_and_recorded_without_raw_error(
    client: TestClient, fleet: set[str], caplog: pytest.LogCaptureFixture,
) -> None:
    identifier = next(iter(fleet))
    with patch("src.services.ssh_connection.paramiko.SSHClient") as ssh:
        ssh.return_value.connect.side_effect = EOFError("SSH 连接失败：private-marker")
        response = client.post(f"/api/v1/monitoring/assets/{identifier}/collect")
    ssh.return_value.close.assert_called_once()
    assert response.status_code == 201
    assert response.json()["status"] == "offline"
    assert response.json()["metrics"] == {}
    assert "SSH" in response.json()["error_message"]
    assert "private-marker" not in response.text + caplog.text


def test_eof_does_not_skip_remaining_asset_or_next_round(
    client: TestClient, database_session: Session, fleet: set[str], caplog: pytest.LogCaptureFixture,
) -> None:
    attempts: list[str] = []
    health = SchedulerHealth()

    def collect(asset: Asset, credential: Credential, secret: str) -> dict[str, object]:
        attempts.append(asset.id)
        if len(attempts) == 1:
            raise EOFError("private-marker")
        return METRICS

    with patch.object(monitoring.monitor_collector, "collect_metrics", side_effect=collect):
        asyncio.run(_two_rounds(client, health))
    assert len(attempts) == 4
    assert set(attempts[:2]) == set(attempts[2:]) == fleet
    snapshots = database_session.scalars(select(MonitoringSnapshot)).all()
    assert [row.asset_id for row in snapshots if row.status == "offline"] == [attempts[0]]
    assert sorted(row.asset_id for row in snapshots if row.status == "online") == sorted(attempts[1:])
    assert "private-marker" not in caplog.text
    assert health.snapshot()["monitoring"]["last_error_at"] is None


def test_unexpected_failure_rolls_back_one_asset_and_continues(
    client: TestClient, database_session: Session, fleet: set[str], caplog: pytest.LogCaptureFixture,
) -> None:
    with patch.object(monitoring.monitor_collector, "collect_metrics", return_value=METRICS), \
            patch.object(monitoring.monitoring_alert_bridge, "sync_events", side_effect=[
                RuntimeError("private-marker"), None, None, None,
            ]) as sync:
        asyncio.run(_two_rounds(client))
    assert sync.call_count == 4
    snapshots = database_session.scalars(select(MonitoringSnapshot)).all()
    assert len(snapshots) == 3
    assert {row.asset_id for row in snapshots} == fleet
    assert all(row.status == "online" for row in snapshots)
    assert "RuntimeError" in caplog.text
    assert "private-marker" not in caplog.text


def test_scheduler_does_not_intercept_cancellation(client: TestClient, fleet: set[str]) -> None:
    with patch.object(monitoring, "_collect_asset_by_id", side_effect=asyncio.CancelledError) as collect:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(_two_rounds(client))
    collect.assert_called_once()


def test_stop_during_failed_worker_prevents_starting_another_asset(
    client: TestClient, fleet: set[str],
) -> None:
    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        stop = asyncio.Event()

        def fail_and_stop(*args: object) -> None:
            loop.call_soon_threadsafe(stop.set)
            raise RuntimeError("private-marker")

        with patch.object(monitoring, "_collect_asset_by_id", side_effect=fail_and_stop) as worker:
            await asyncio.wait_for(monitoring.run_scheduler(
                client.app.state.session_factory, client.app.state.credential_vault, 0, stop,
            ), timeout=5)
        worker.assert_called_once()

    asyncio.run(scenario())
