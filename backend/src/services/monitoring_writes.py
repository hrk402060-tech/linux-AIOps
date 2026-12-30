"""Serialize sample and policy changes for one asset after network I/O."""

from dataclasses import dataclass, field
from datetime import datetime
import logging

from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.models.asset import Asset, AssetLifecycleStatus, AssetStatus
from src.models.credential import Credential
from src.models.monitoring import (
    MonitoringAlertState, MonitoringPolicy, MonitoringSnapshot,
)
from src.schemas.monitoring import MonitoringPolicyResponse, MonitoringPolicyUpdate
from src.services.monitoring_rules import METRICS, aware
from src.services.observability import freshness_threshold_seconds
from src.services.platform_settings import connection_policy

LOGGER = logging.getLogger(__name__)


class MonitoringError(ValueError):
    pass


@dataclass(frozen=True)
class SampleTarget:
    asset_id: str
    host: str
    port: int
    credential_id: str | None
    username: str | None = field(repr=False)
    nonce: bytes | None = field(repr=False)

    @classmethod
    def capture(cls, asset: Asset, credential: Credential | None) -> "SampleTarget":
        if asset.lifecycle_status != AssetLifecycleStatus.ENABLED:
            raise MonitoringError("已停用或归档资产不能执行监控采集")
        return cls(
            asset.id, asset.host, asset.ssh_port, asset.credential_id,
            credential.username if credential else None, credential.nonce if credential else None,
        )


def _lock_asset(session: Session, asset_id: str) -> Asset:
    if session.get_bind().dialect.name == "sqlite":
        # SQLite ignores FOR UPDATE. Reserve its writer lock without changing timestamps.
        session.execute(update(Asset).where(Asset.id == asset_id).values(
            updated_at=Asset.updated_at,
        ).execution_options(synchronize_session=False))
    asset = session.get(Asset, asset_id, with_for_update=True, populate_existing=True)
    if asset is None:
        raise MonitoringError("资产不存在")
    return asset


def prepare_sample(
    session: Session, target: SampleTarget, now: datetime, status: AssetStatus, error: str | None,
) -> tuple[Asset, MonitoringSnapshot | None]:
    session.flush()
    asset = _lock_asset(session, target.asset_id)
    credential = session.get(
        Credential, asset.credential_id, populate_existing=True, with_for_update=True,
    ) if asset.credential_id else None
    if SampleTarget.capture(asset, credential) != target:
        raise MonitoringError("采集期间服务器地址、端口或凭据已变更，请重新采集")
    existing = session.scalar(select(MonitoringSnapshot).where(
        MonitoringSnapshot.asset_id == asset.id, MonitoringSnapshot.collected_at >= now,
    ).order_by(MonitoringSnapshot.collected_at.desc(), MonitoringSnapshot.id.desc()).limit(1))
    if existing is not None:
        return asset, existing
    if asset.last_checked_at is None or aware(asset.last_checked_at) <= now:
        asset.status = status
        asset.check_message = error or "只读 SSH 监控采集成功"
        asset.last_checked_at = now
    if credential and status == AssetStatus.ONLINE and (
        credential.last_used_at is None or aware(credential.last_used_at) < now
    ):
        credential.last_used_at = now
    return asset, None


def ensure_policy(session: Session, asset_id: str) -> MonitoringPolicy:
    policy = session.get(MonitoringPolicy, asset_id, populate_existing=True)
    if policy is None:
        policy = MonitoringPolicy(asset_id=asset_id)
        session.add(policy)
        session.flush()
    return policy


def _aware(value: datetime | None) -> datetime | None:
    return aware(value) if value is not None else None


def in_maintenance(policy: MonitoringPolicy | MonitoringPolicyResponse, now: datetime) -> bool:
    start, end = _aware(policy.maintenance_start), _aware(policy.maintenance_end)
    return bool(start and end and start <= now <= end)


def interrupt_pending(state: MonitoringAlertState | None) -> None:
    if state is not None and state.status == "pending":
        state.status, state.exceeded_since, state.triggered_at = "normal", None, None


def check_continuity(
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
            interrupt_pending(state)


def update_policy(
    session: Session, asset: Asset, payload: MonitoringPolicyUpdate
) -> MonitoringPolicy:
    asset_id = asset.id
    try:
        _lock_asset(session, asset_id)
        policy = ensure_policy(session, asset_id)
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
                MonitoringAlertState.asset_id == asset_id, MonitoringAlertState.status == "pending",
            )
            if "duration_minutes" not in changed:
                pending = pending.where(MonitoringAlertState.metric.in_(affected))
            for state in session.scalars(pending.execution_options(populate_existing=True)):
                interrupt_pending(state)
        for field, value in changes.items():
            setattr(policy, field, value)
        session.commit()
        session.refresh(policy)
        return policy
    except (SQLAlchemyError, MonitoringError) as exc:
        session.rollback()
        LOGGER.warning("Monitoring policy write failed for %s: %s", asset_id, type(exc).__name__)
        raise
