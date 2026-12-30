import asyncio
from datetime import datetime, timedelta, timezone
import logging
from collections.abc import Callable
from time import monotonic
from uuid import uuid4

from cryptography.exceptions import InvalidTag
from paramiko import SSHException
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from src.models.asset import Asset, AssetEnvironment, AssetLifecycleStatus, AssetStatus
from src.models.monitoring import (
    MonitoringAlertState, MonitoringEvent, MonitoringPolicy, MonitoringSnapshot,
)
from src.schemas.monitoring import MonitoringPolicyResponse, MonitoringPolicyUpdate
from src.services import monitor_collector, monitoring_alert_bridge
from src.services.dashboard_queries import get_latest_snapshots
from src.services.monitoring_failures import TRANSPORT, failure_message as _failure_message
from src.services.monitoring_fleet import read_policies
from src.services.monitoring_rules import METRICS, alert_value, is_fresh
from src.services.observability import DEFAULT_MONITORING_INTERVAL_SECONDS, freshness_threshold_seconds
from src.services.platform_settings import connection_policy
from src.services.crypto import CredentialCryptoError, CredentialVault
from src.services.scan_engine import ScanCollectionError
from src.services.scheduler_health import SchedulerHealth

LOGGER = logging.getLogger(__name__)


class MonitoringError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def ensure_policy(session: Session, asset_id: str) -> MonitoringPolicy:
    policy = session.get(MonitoringPolicy, asset_id)
    if policy is None:
        policy = MonitoringPolicy(asset_id=asset_id)
        session.add(policy)
        session.flush()
    return policy


def collect_asset(session: Session, asset: Asset, vault: CredentialVault) -> MonitoringSnapshot:
    if asset.lifecycle_status != AssetLifecycleStatus.ENABLED:
        raise MonitoringError("已停用或归档资产不能执行监控采集")
    now = _now()
    credential = asset.credential
    online: bool | None
    try:
        if credential is None:
            raise MonitoringError("资产未绑定 SSH 凭据")
        secret = vault.decrypt(
            credential.encrypted_secret, credential.nonce, credential.id,
            credential.credential_type.value, credential.key_version,
        )
        metrics = monitor_collector.collect_metrics(asset, credential, secret)
    except (
        CredentialCryptoError, InvalidTag, MonitoringError, ScanCollectionError,
        UnicodeError, EOFError, OSError, SSHException,
    ) as exc:
        LOGGER.warning("Monitoring collection failed for asset %s: %s", asset.id, type(exc).__name__)
        metrics = {}
        error_message = "SSH 凭据不可用，资产未绑定凭据" if credential is None else _failure_message(exc)
        online = False if error_message.startswith(TRANSPORT) else None
        asset.status = AssetStatus.OFFLINE if online is False else AssetStatus.UNKNOWN
        asset.check_message = error_message
    else:
        online = True
        error_message = None
        asset.status = AssetStatus.ONLINE
        asset.check_message = "只读 SSH 监控采集成功"
        credential.last_used_at = now
    policy = ensure_policy(session, asset.id)
    # Both evaluators query state; keep the current batch pending until the bridge sees it.
    with session.no_autoflush:
        _availability(session, asset, policy, online, now)
        _evaluate(session, asset, policy, metrics, now)
        events = [item for item in session.new if isinstance(item, MonitoringEvent) and item.asset_id == asset.id]
    monitoring_alert_bridge.sync_events(
        session, asset, events, vault, recovery_notify=policy.recovery_notify,
    )
    snapshot = MonitoringSnapshot(
        id=str(uuid4()), asset_id=asset.id, status=asset.status.value if online is not None else "failed",
        metrics=metrics,
        error_message=error_message, read_only=True, collected_at=now,
    )
    asset.last_checked_at = now
    session.add(snapshot)
    session.commit()
    session.refresh(snapshot)
    return snapshot


def _in_maintenance(policy: MonitoringPolicy | MonitoringPolicyResponse, now: datetime) -> bool:
    start, end = _aware(policy.maintenance_start), _aware(policy.maintenance_end)
    return bool(start and end and start <= now <= end)


def _interrupt_pending(state: MonitoringAlertState | None) -> None:
    if state is not None and state.status == "pending":
        state.status, state.exceeded_since, state.triggered_at = "normal", None, None


def _check_continuity(
    session: Session, asset_id: str, policy: MonitoringPolicy,
    states: list[MonitoringAlertState], now: datetime,
) -> None:
    pending = [state for state in states if state.status == "pending"]
    if not pending:
        return
    previous = _aware(session.scalar(select(func.max(MonitoringSnapshot.collected_at)).where(
        MonitoringSnapshot.asset_id == asset_id,
    )))
    max_gap = freshness_threshold_seconds(connection_policy(session).collection_interval_seconds)
    start, end = _aware(policy.maintenance_start), _aware(policy.maintenance_end)
    for state in pending:
        since = _aware(state.exceeded_since)
        if (
            since is None or since > now
            or not 0 <= (now - (previous or since)).total_seconds() <= max_gap
            or (start and end and start <= now and end >= since)
        ):
            _interrupt_pending(state)


def _availability(
    session: Session, asset: Asset, policy: MonitoringPolicy, online: bool | None, now: datetime
) -> None:
    state = session.scalar(select(MonitoringAlertState).where(
        MonitoringAlertState.asset_id == asset.id,
        MonitoringAlertState.metric == "availability",
    ))
    if online is None:
        _interrupt_pending(state)
        return
    if state is not None:
        _check_continuity(session, asset.id, policy, [state], now)
    if state is None:
        state = MonitoringAlertState(
            id=str(uuid4()), asset_id=asset.id, metric="availability", status="normal",
            last_value=float(online), threshold=1,
        )
        session.add(state)
    _transition(session, asset, policy, state, "服务器连接", float(online), 1, now)


def _evaluate(
    session: Session, asset: Asset, policy: MonitoringPolicy, metrics: dict[str, object], now: datetime
) -> None:
    rows = session.scalars(select(MonitoringAlertState).where(
        MonitoringAlertState.asset_id == asset.id, MonitoringAlertState.metric.in_(METRICS),
    ))
    states = {row.metric: row for row in rows}
    _check_continuity(session, asset.id, policy, list(states.values()), now)
    for metric, (field, label) in METRICS.items():
        state = states.get(metric)
        threshold = float(getattr(policy, field))
        value = alert_value(metrics, metric, threshold)
        if value is None:
            _interrupt_pending(state)
            continue
        if state is None:
            state = MonitoringAlertState(id=str(uuid4()), asset_id=asset.id, metric=metric, status="normal", last_value=value, threshold=threshold)
            session.add(state)
        _transition(session, asset, policy, state, label, value, threshold, now)


def _transition(
    session: Session, asset: Asset, policy: MonitoringPolicy, state: MonitoringAlertState,
    label: str, value: float, threshold: float, now: datetime,
) -> None:
    if state.threshold != threshold:
        _interrupt_pending(state)
    state.last_value, state.threshold = value, threshold
    connection = state.metric == "availability"
    healthy = value >= threshold if connection else value <= threshold
    if healthy:
        if state.status == "triggered":
            _event(session, asset, state.metric, "recovered", value, threshold, f"{label}已恢复", now)
        state.status, state.exceeded_since, state.triggered_at = "normal", None, None
        return
    if state.status == "triggered":
        return
    if _in_maintenance(policy, now):
        if state.status != "suppressed":
            reason = "服务器离线" if connection else f"{label}超限"
            _event(session, asset, state.metric, "suppressed", value, threshold, f"{reason}，维护窗口内已抑制", now)
        state.status, state.exceeded_since, state.triggered_at = "suppressed", None, None
        return
    if state.status in {"normal", "suppressed"}:
        state.status, state.exceeded_since = "pending", now
    exceeded_since = _aware(state.exceeded_since) or now
    if state.status == "pending" and now - exceeded_since >= timedelta(minutes=policy.duration_minutes):
        state.status, state.triggered_at = "triggered", now
        reason = "服务器持续离线" if connection else f"{label}持续超限"
        _event(session, asset, state.metric, "triggered", value, threshold, reason, now)


def _event(
    session: Session, asset: Asset, metric: str, kind: str, value: float,
    threshold: float, message: str, now: datetime,
) -> None:
    session.add(MonitoringEvent(id=str(uuid4()), asset_id=asset.id, asset_name=asset.name, metric=metric, event_type=kind, value=value, threshold=threshold, message=message, occurred_at=now))


def update_policy(
    session: Session, asset: Asset, payload: MonitoringPolicyUpdate
) -> MonitoringPolicy:
    policy = ensure_policy(session, asset.id)
    changes = payload.model_dump(exclude_unset=True)
    start = _aware(changes.get("maintenance_start", policy.maintenance_start))
    end = _aware(changes.get("maintenance_end", policy.maintenance_end))
    if changes.keys() & {"maintenance_start", "maintenance_end"} and (start is None) != (end is None):
        raise MonitoringError("请同时设置或清空维护开始和结束时间")
    if start and end and end <= start:
        raise MonitoringError("维护结束时间必须晚于开始时间")
    changed = {field for field, value in changes.items() if getattr(policy, field) != value}
    affected = {metric for metric, (field, _) in METRICS.items() if field in changed}
    if affected or "duration_minutes" in changed:
        pending = select(MonitoringAlertState).where(
            MonitoringAlertState.asset_id == asset.id, MonitoringAlertState.status == "pending",
        )
        if "duration_minutes" not in changed:
            pending = pending.where(MonitoringAlertState.metric.in_(affected))
        for state in session.scalars(pending):
            _interrupt_pending(state)
    for field, value in changes.items():
        setattr(policy, field, value)
    session.commit()
    session.refresh(policy)
    return policy


def list_snapshots(
    session: Session, asset_id: str, limit: int, hours: int
) -> list[MonitoringSnapshot]:
    since = _now() - timedelta(hours=hours)
    return list(session.scalars(select(MonitoringSnapshot).where(MonitoringSnapshot.asset_id == asset_id, MonitoringSnapshot.collected_at >= since).order_by(MonitoringSnapshot.collected_at.desc()).limit(limit)))


def list_events(
    session: Session, limit: int, visible_asset_ids: set[str] | None = None
) -> list[MonitoringEvent]:
    statement = select(MonitoringEvent)
    if visible_asset_ids is not None:
        statement = statement.where(MonitoringEvent.asset_id.in_(visible_asset_ids))
    return list(session.scalars(
        statement.order_by(MonitoringEvent.occurred_at.desc()).limit(limit)
    ))


def get_overview(
    session: Session, visible_asset_ids: set[str] | None = None,
    monitoring_interval_seconds: int = DEFAULT_MONITORING_INTERVAL_SECONDS,
) -> dict[str, object]:
    statement = select(Asset.id, Asset.name, Asset.host, Asset.lifecycle_status).where(
        Asset.lifecycle_status != AssetLifecycleStatus.ARCHIVED
    )
    if visible_asset_ids is not None:
        statement = statement.where(Asset.id.in_(visible_asset_ids))
    assets = session.execute(statement.order_by(Asset.name, Asset.id)).all()
    asset_ids = [asset.id for asset in assets]
    policies = read_policies(session, asset_ids)
    snapshots = get_latest_snapshots(session, asset_ids, include_details=True)
    alert_counts = dict(session.execute(
        select(MonitoringAlertState.asset_id, func.count(MonitoringAlertState.id))
        .where(
            MonitoringAlertState.asset_id.in_(asset_ids),
            MonitoringAlertState.status == "triggered",
        ).group_by(MonitoringAlertState.asset_id)
    ).all()) if asset_ids else {}
    rows: list[dict[str, object]] = []
    maintenance = abnormal = online = offline = 0
    now = _now()
    stale_after = freshness_threshold_seconds(monitoring_interval_seconds)
    for asset in assets:
        policy = policies[asset.id]
        latest = snapshots.get(asset.id)
        alerts = alert_counts.get(asset.id, 0)
        abnormal += int(alerts > 0)
        maintenance += int(_in_maintenance(policy, now))
        stale = latest is not None and not is_fresh(latest, now, stale_after)
        if latest and not stale and asset.lifecycle_status == AssetLifecycleStatus.ENABLED:
            online += int(latest.status == "online")
            offline += int(latest.status == "offline")
        rows.append({"asset_id": asset.id, "asset_name": asset.name, "host": asset.host,
                     "latest_snapshot": latest, "stale": stale, "active_alerts": alerts, "policy": policy})
    rows.sort(key=lambda row: (int(row["active_alerts"]), row["asset_name"]), reverse=True)
    return {"summary": {"total": len(rows), "online": online, "offline": offline, "abnormal": abnormal, "maintenance": maintenance}, "assets": rows}


async def run_scheduler(
    session_factory: sessionmaker[Session], vault: CredentialVault,
    interval: int | Callable[[], int], stop: asyncio.Event,
    health: SchedulerHealth | None = None,
) -> None:
    last_collection = monotonic()
    while not stop.is_set():
        try:
            current_interval = interval() if callable(interval) else interval
        except Exception as exc:
            LOGGER.error("Monitoring interval unavailable: %s", type(exc).__name__)
            if health is not None:
                health.record("monitoring", success=False)
            await asyncio.sleep(1)
            continue
        try:
            await asyncio.wait_for(stop.wait(), timeout=min(1, max(0.01, current_interval - (monotonic() - last_collection))))
            continue
        except TimeoutError:
            if monotonic() - last_collection < current_interval:
                continue
        last_collection = monotonic()
        try:
            asset_ids = await asyncio.to_thread(_scheduled_assets, session_factory)
        except Exception as exc:
            LOGGER.error("Monitoring asset query failed: %s", type(exc).__name__)
            if health is not None:
                health.record("monitoring", success=False)
            continue
        success = True
        for asset_id in asset_ids:
            if stop.is_set():
                return
            try:
                await asyncio.to_thread(_collect_asset_by_id, session_factory, vault, asset_id)
            except Exception as exc:
                # The worker's session is closed here. Never log exception text or query parameters.
                LOGGER.error("Monitoring worker failed for asset %s: %s", asset_id, type(exc).__name__)
                success = False
        if health is not None:
            health.record("monitoring", success=success)


def _scheduled_assets(session_factory: sessionmaker[Session]) -> list[str]:
    with session_factory() as session:
        statement = select(Asset.id).where(
            Asset.credential_id.is_not(None),
            Asset.lifecycle_status == AssetLifecycleStatus.ENABLED,
        )
        if connection_policy(session).collection_scope == "production_assets":
            statement = statement.where(Asset.environment == AssetEnvironment.PRODUCTION)
        return list(session.scalars(statement))


def _collect_asset_by_id(
    session_factory: sessionmaker[Session], vault: CredentialVault, asset_id: str
) -> None:
    with session_factory() as session:
        asset = session.get(Asset, asset_id)
        if asset is not None:
            collect_asset(session, asset, vault)
