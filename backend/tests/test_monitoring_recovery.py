from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.models.alert import Alert, AlertTimeline
from src.models.alert_notification import AlertNotification
from src.models.asset import Asset
from src.models.credential import Credential, CredentialType
from src.models.monitoring import MonitoringAlertState, MonitoringEvent
from src.services import monitoring
from test_monitoring_fleet import make_asset


def _states(session: Session) -> dict[str, MonitoringAlertState]:
    session.flush()
    return {state.metric: state for state in session.scalars(select(MonitoringAlertState))}


def test_unobserved_metrics_neither_recover_nor_confirm_breaches(database_session: Session) -> None:
    session = database_session
    asset = make_asset(session, "recovery")
    policy = monitoring.ensure_policy(session, asset.id)
    policy.duration_minutes = 0
    now = datetime.now(timezone.utc)
    high = {"disk_percent": 97, "inode_percent": 93, "load_1m": 101.5}
    monitoring._evaluate(session, asset, policy, high, now)
    states = _states(session)
    assert set(states) == set(high)
    assert all(state.status == "triggered" for state in states.values())
    for unavailable in [
        {},
        {"disk_percent": 0, "disk_observed": False, "inode_percent": 0, "inode_observed": False},
        {"disk_percent": None, "inode_percent": True, "load_1m": -1},
        {"disk_percent": "0", "inode_percent": float("nan"), "load_1m": float("inf")},
        {"disk_percent": 110, "inode_percent": -1, "load_1m": 10**400},
        {"cpu_percent": 101, "swap_percent": 200, "memory_percent": "99"},
    ]:
        monitoring._evaluate(session, asset, policy, unavailable, now + timedelta(minutes=1))
        states = _states(session)
        assert {name: row.last_value for name, row in states.items()} == high
        assert all(state.status == "triggered" for state in states.values())
    assert session.scalars(select(MonitoringEvent.event_type)).all() == ["triggered"] * 3
    measured = {"disk_percent": 0, "disk_observed": True, "inode_percent": 0, "inode_observed": True}
    monitoring._evaluate(session, asset, policy, measured, now + timedelta(minutes=2))
    states = _states(session)
    assert states["load_1m"].status == "triggered"
    assert states["disk_percent"].status == states["inode_percent"].status == "normal"
    recovered = session.scalars(select(MonitoringEvent).where(MonitoringEvent.event_type == "recovered"))
    assert {event.metric: event.value for event in recovered} == {"disk_percent": 0, "inode_percent": 0}


def test_partial_inode_observation_can_trigger_but_not_prove_recovery(database_session: Session) -> None:
    asset = make_asset(database_session, "partial")
    policy = monitoring.ensure_policy(database_session, asset.id)
    policy.duration_minutes = 0
    for maximum, complete, expected in [(97, False, "triggered"), (10, False, "triggered"), (10, True, "normal")]:
        metrics = {
            "inode_percent": maximum, "inode_observed": True,
            "disks": [{"mount": "/", "inode_observed": True, "inode_percent": maximum},
                      {"mount": "/data", "inode_observed": complete, "inode_percent": 0}],
        }
        monitoring._evaluate(database_session, asset, policy, metrics, datetime.now(timezone.utc))
        state = _states(database_session)["inode_percent"]
        assert state.status == expected
        assert state.last_value == (97 if expected == "triggered" else 10)


@pytest.mark.parametrize("missing", [{}, {"disk_percent": 96, "disk_observed": False}])
def test_data_gap_restarts_pending_duration(
    database_session: Session, missing: dict[str, object],
) -> None:
    session = database_session
    asset = make_asset(session, "pending")
    policy = monitoring.ensure_policy(session, asset.id)
    policy.duration_minutes = 5
    now = datetime.now(timezone.utc)
    high = {"disk_percent": 96}
    for minutes, metrics, expected in [
        (0, high, "pending"), (4, missing, "normal"), (5, high, "pending"),
        (9, high, "pending"), (10, high, "triggered"),
    ]:
        monitoring._evaluate(session, asset, policy, metrics, now + timedelta(minutes=minutes))
        disk = _states(session)["disk_percent"]
        assert disk.status == expected
        assert disk.last_value == 96
        if expected == "normal":
            assert disk.exceeded_since is None
    assert session.scalars(select(MonitoringEvent.event_type)).all() == ["triggered"]


def test_unknown_availability_interrupts_pending_but_preserves_active_incident(
    database_session: Session,
) -> None:
    session = database_session
    asset = make_asset(session, "no-status")
    policy = monitoring.ensure_policy(session, asset.id)
    now = datetime.now(timezone.utc)
    monitoring._availability(session, asset, policy, None, now)
    assert not _states(session)
    for minutes, online, status in [
        (0, False, "pending"), (4, None, "normal"), (6, False, "pending"),
        (11, False, "triggered"), (13, None, "triggered"), (15, True, "normal"),
    ]:
        monitoring._availability(session, asset, policy, online, now + timedelta(minutes=minutes))
        state = _states(session)["availability"]
        assert state.status == status
        if online is None:
            assert state.last_value == 0
    assert sorted(session.scalars(select(MonitoringEvent.event_type))) == ["recovered", "triggered"]


@pytest.fixture
def monitored(client: TestClient, database_session: Session) -> Asset:
    vault = client.app.state.credential_vault
    identifier = str(uuid4())
    encrypted, nonce = vault.encrypt(str(uuid4()), identifier, "password")
    database_session.add(Credential(
        id=identifier, name="recovery", credential_type=CredentialType.PASSWORD,
        username="monitor", encrypted_secret=encrypted, nonce=nonce, key_version=vault.key_version,
    ))
    database_session.flush()
    return make_asset(database_session, "test-recovery", credential_id=identifier)


@pytest.mark.parametrize("notify", [False, True])
@pytest.mark.parametrize("maintenance", [False, True])
def test_recovery_updates_alert_and_timeline_once_even_when_muted(
    client: TestClient, database_session: Session, monitored: Asset, notify: bool, maintenance: bool,
) -> None:
    session = database_session
    session.autoflush = maintenance
    vault = client.app.state.credential_vault
    policy = monitoring.ensure_policy(session, monitored.id)
    policy.duration_minutes, policy.recovery_notify = 0, notify
    high, healthy = {"disk_percent": 98}, {"disk_percent": 0}
    with patch.object(monitoring.monitor_collector, "collect_metrics", side_effect=[
        high, EOFError(), EOFError(), high, healthy, healthy,
    ]):
        monitoring.collect_asset(session, monitored, vault)
        monitoring.collect_asset(session, monitored, vault)
        if maintenance:
            now = datetime.now(timezone.utc)
            policy.maintenance_start = now - timedelta(minutes=1)
            policy.maintenance_end = now + timedelta(minutes=1)
        monitoring.collect_asset(session, monitored, vault)
        states = _states(session)
        assert states["disk_percent"].status == states["availability"].status == "triggered"
        alerts = session.scalars(select(Alert)).all()
        assert len(alerts) == 2
        assert all(alert.status == "open" for alert in alerts)
        alerts[0].status = "acknowledged"
        for _ in range(3):
            monitoring.collect_asset(session, monitored, vault)
    assert all(state.status == "normal" for state in _states(session).values())
    events = session.scalars(select(MonitoringEvent)).all()
    assert sorted((e.metric, e.event_type) for e in events) == [
        ("availability", "recovered"), ("availability", "triggered"),
        ("disk_percent", "recovered"), ("disk_percent", "triggered"),
    ]
    session.expire_all()
    for alert in alerts:
        assert alert.status == "resolved"
        timeline = session.scalars(select(AlertTimeline).where(
            AlertTimeline.alert_id == alert.id, AlertTimeline.event_type == "monitoring_recovered",
        )).one()
        assert timeline.status == "resolved"
        kinds = session.scalars(select(AlertNotification.kind).where(
            AlertNotification.alert_id == alert.id,
        )).all()
        assert kinds.count("alert_received") == 1
        assert kinds.count("recovery_result") == int(notify)
