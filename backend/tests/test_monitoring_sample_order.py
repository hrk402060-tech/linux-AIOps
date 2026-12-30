from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.models.alert import Alert
from src.models.alert_notification import AlertNotification
from src.models.asset import Asset, AssetLifecycleStatus, AssetStatus
from src.models.credential import Credential, CredentialType
from src.models.monitoring import MonitoringAlertState, MonitoringEvent, MonitoringPolicy, MonitoringSnapshot
from src.schemas.monitoring import MonitoringPolicyUpdate
from src.services import monitoring, monitoring_fleet
from src.services.monitoring_rules import aware
from test_monitoring_fleet import make_asset, make_snapshot

START = datetime(2026, 12, 20, 8, tzinfo=timezone.utc)


@pytest.fixture
def target(client: TestClient, database_session: Session) -> Asset:
    vault = client.app.state.credential_vault
    identifier = str(uuid4())
    encrypted, nonce = vault.encrypt(str(uuid4()), identifier, "password")
    database_session.add(Credential(
        id=identifier, name="sample-order", credential_type=CredentialType.PASSWORD,
        username="monitor", encrypted_secret=encrypted, nonce=nonce, key_version=vault.key_version,
    ))
    database_session.flush()
    asset = make_asset(database_session, "sample-order", credential_id=identifier)
    database_session.add(MonitoringPolicy(
        asset_id=asset.id, duration_minutes=0, severity_rules={"duration_minutes": 0},
    ))
    database_session.commit()
    return asset


@pytest.mark.parametrize("seconds", [5, 0])
@pytest.mark.parametrize("late", [30, None])
def test_late_or_duplicate_collection_cannot_reverse_newer_state(
    client: TestClient, database_session: Session, target: Asset, seconds: int, late: int | None,
) -> None:
    vault = client.app.state.credential_vault
    newest = START + timedelta(seconds=seconds)
    notification_ids: set[str] = set()

    def slow(*_args: object) -> dict[str, object]:
        with client.app.state.session_factory() as other, patch.object(
            monitoring.monitor_collector, "collect_metrics", return_value={"cpu_percent": 96},
        ):
            monitoring.collect_asset(other, other.get(Asset, target.id), vault)
            notification_ids.update(other.scalars(select(AlertNotification.id)))
        if late is None:
            raise EOFError()
        return {"cpu_percent": late}

    with patch.object(monitoring, "_now", side_effect=[START, newest]), patch.object(
        monitoring.monitor_collector, "collect_metrics", side_effect=slow,
    ):
        result = monitoring.collect_asset(database_session, target, vault)

    database_session.expire_all()
    assert database_session.scalars(select(MonitoringEvent.event_type)).all() == ["triggered"]
    assert database_session.scalars(select(Alert.status)).all() == ["open"]
    notifications = database_session.scalars(select(AlertNotification)).all()
    assert {item.id for item in notifications} == notification_ids
    assert [item.kind for item in notifications if item.kind != "diagnostic_result"] == ["alert_received"]
    cpu = database_session.scalars(select(MonitoringAlertState).where(
        MonitoringAlertState.metric == "cpu_percent",
    )).one()
    assert (cpu.status, cpu.last_value) == ("triggered", 96)
    assert target.status == AssetStatus.ONLINE and aware(target.last_checked_at) == newest
    assert aware(target.credential.last_used_at) == newest
    assert database_session.scalars(select(MonitoringSnapshot.id)).all() == [result.id]
    assert result.metrics == {"cpu_percent": 96} and aware(result.collected_at) == newest


def test_simultaneous_equal_samples_share_one_snapshot_and_trigger(
    client: TestClient, database_session: Session, target: Asset,
) -> None:
    session_factory = client.app.state.session_factory
    asset_id = target.id
    barrier = Barrier(2, timeout=10)

    def collect(*_args: object) -> dict[str, object]:
        barrier.wait()
        return {"cpu_percent": 96}

    def worker() -> str:
        with session_factory() as session:
            asset = session.get(Asset, asset_id)
            return monitoring.collect_asset(session, asset, client.app.state.credential_vault).id

    with patch.object(monitoring, "_now", return_value=START), patch.object(
        monitoring.monitor_collector, "collect_metrics", side_effect=collect,
    ), ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(worker) for _ in range(2)]
        ids = [job.result(timeout=20) for job in jobs]
    assert ids[0] == ids[1]
    assert database_session.scalars(select(MonitoringSnapshot.id)).all() == [ids[0]]
    assert database_session.scalars(select(MonitoringEvent.event_type)).all() == ["triggered"]
    assert database_session.scalars(select(Alert.status)).all() == ["open"]


@pytest.mark.parametrize("change", ["host", "credential", "rotation", "disabled"])
def test_collection_discarded_when_target_changes_in_flight(
    client: TestClient, database_session: Session, target: Asset, change: str,
) -> None:
    def slow(*_args: object) -> dict[str, object]:
        with client.app.state.session_factory() as other:
            current = other.get(Asset, target.id)
            if change == "host":
                current.host = "192.0.2.1"
            elif change == "credential":
                current.credential_id = None
            elif change == "rotation":
                credential = current.credential
                credential.encrypted_secret, credential.nonce = client.app.state.credential_vault.encrypt(
                    str(uuid4()), credential.id, credential.credential_type.value,
                )
            else:
                current.lifecycle_status = AssetLifecycleStatus.DISABLED
            other.commit()
        return {"cpu_percent": 98}

    with patch.object(monitoring.monitor_collector, "collect_metrics", side_effect=slow), \
            pytest.raises(monitoring.MonitoringError):
        monitoring.collect_asset(database_session, target, client.app.state.credential_vault)
    assert database_session.scalar(select(MonitoringSnapshot)) is None
    assert database_session.scalar(select(MonitoringAlertState)) is None
    assert database_session.scalar(select(AlertNotification)) is None
    assert database_session.get(Asset, target.id).last_checked_at is None


def test_policy_refresh_honors_maintenance_set_during_collection(
    client: TestClient, database_session: Session, target: Asset,
) -> None:
    cached = database_session.get(MonitoringPolicy, target.id)

    def slow(*_args: object) -> dict[str, object]:
        with client.app.state.session_factory() as other:
            monitoring.update_policy(other, other.get(Asset, target.id), MonitoringPolicyUpdate(
                maintenance_start=START, maintenance_end=START + timedelta(minutes=1),
            ))
        return {"cpu_percent": 96}

    with patch.object(monitoring, "_now", return_value=START), patch.object(
        monitoring.monitor_collector, "collect_metrics", side_effect=slow,
    ):
        monitoring.collect_asset(database_session, target, client.app.state.credential_vault)
    assert database_session.scalars(select(MonitoringEvent.event_type)).all() == ["suppressed"]
    assert database_session.scalar(select(AlertNotification)) is None
    assert aware(cached.maintenance_start) == START


@pytest.mark.parametrize("gap, expected", [(360, "critical"), (900, "critical"), (901, "pending_critical")])
def test_fleet_preserves_preceding_sample_until_latest_expires(
    database_session: Session, gap: int, expected: str,
) -> None:
    asset = make_asset(database_session, "boundary")
    newest = START + timedelta(seconds=gap)
    make_snapshot(database_session, asset, START, cpu_percent=96)
    make_snapshot(database_session, asset, newest, cpu_percent=96)
    database_session.commit()
    for age in (0, 870, 900, 901):
        with patch.object(monitoring_fleet, "utc_now", return_value=newest + timedelta(seconds=age)):
            row = monitoring_fleet.get_fleet(database_session, None, 300)["assets"][0]
        assert row["stale"] == (age > 900)
        assert row["resource_statuses"]["cpu"] == ("unknown" if age > 900 else expected)
