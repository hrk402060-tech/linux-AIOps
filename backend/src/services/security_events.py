from datetime import datetime, timezone

from sqlalchemy import ColumnElement, and_, func, literal, or_, select
from sqlalchemy.orm import Session

from src.models.alert import Alert
from src.models.asset import Asset, AssetLifecycleStatus
from src.models.knowledge import KnowledgeSyncRun
from src.models.monitoring import MonitoringEvent
from src.models.scan_task import ScanTask, ScanStatus
from src.models.security_event import EventDisposition
from src.models.vulnerability import VulnerabilityCase, VulnerabilityFinding


def event_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def disposition_scope(dialect: str, allowed: set[str]) -> ColumnElement[bool]:
    # Scan events encode the asset in their ID. Other events reference the source table.
    key = EventDisposition.event_id
    platform = key.startswith("knowledge:")
    if not allowed:
        return platform
    payload = func.substr(key, len("scan:") + 1)
    position = func.strpos(payload, ":") if dialect == "postgresql" else func.instr(payload, ":")
    return or_(
        platform,
        and_(key.startswith("scan:"), position > 1, func.substr(payload, position + 1).in_(allowed)),
        *(key.in_(select(literal(prefix) + model.id).where(model.asset_id.in_(allowed)))
          for prefix, model in (("alert:", Alert), ("monitoring:", MonitoringEvent),
                                ("vulnerability:", VulnerabilityCase))),
    )


def list_events(
    session: Session, visible_asset_ids: set[str] | None = None,
) -> list[dict[str, object]]:
    asset_query = select(Asset.id, Asset.name).where(Asset.lifecycle_status != AssetLifecycleStatus.ARCHIVED)
    if visible_asset_ids is not None:
        asset_query = asset_query.where(Asset.id.in_(visible_asset_ids))
    assets = {item.id: item.name for item in session.execute(asset_query)}
    events: list[dict[str, object]] = []

    def append(source: str, identity: str, title: str, severity: str,
               asset_id: str | None, occurred_at: datetime, recovered: bool = False,
               status: str = 'open') -> None:
        if asset_id is not None and asset_id not in assets:
            return
        events.append(dict(id=f'{source}:{identity}', source=source, title=title,
                           severity=severity, asset_id=asset_id,
                           asset_name=assets[asset_id] if asset_id is not None else '平台',
                           occurred_at=event_utc(occurred_at), recovered=recovered, status=status))

    for item in session.scalars(select(MonitoringEvent).where(MonitoringEvent.asset_id.in_(assets))):
        append('monitoring', item.id, item.message, 'medium', item.asset_id,
               item.occurred_at, item.event_type == 'recovered')
    for item in session.execute(select(
        ScanTask.id, ScanTask.name, ScanTask.asset_ids, ScanTask.finished_at, ScanTask.created_at,
    ).where(ScanTask.status == ScanStatus.FAILED, ScanTask.archived.is_(False))):
        for asset_id in item.asset_ids:
            append('scan', f'{item.id}:{asset_id}', f'扫描失败：{item.name}', 'high',
                   asset_id, item.finished_at or item.created_at)
    for item in session.scalars(select(KnowledgeSyncRun).where(KnowledgeSyncRun.status == 'failed')):
        append('knowledge', item.id, '知识库同步失败', 'high', None, item.started_at)
    alert_statuses = {
        'open': 'open', 'acknowledged': 'acknowledged',
        'in_progress': 'in_progress', 'resolved': 'closed', 'closed': 'closed',
    }
    for item in session.execute(select(
        Alert.id, Alert.title, Alert.severity, Alert.asset_id, Alert.received_at, Alert.status,
    ).where(Alert.asset_id.in_(assets))):
        append(
            'alert', item.id, item.title, item.severity, item.asset_id,
            item.received_at, False, alert_statuses.get(item.status, 'open'),
        )
    for case in session.scalars(select(VulnerabilityCase).where(VulnerabilityCase.asset_id.in_(assets))):
        finding = session.scalar(select(VulnerabilityFinding).where(
            VulnerabilityFinding.case_id == case.id
        ).order_by(VulnerabilityFinding.detected_at.desc()).limit(1))
        if finding is not None:
            append('vulnerability', case.id, case.cve_id, finding.severity, case.asset_id,
                   finding.detected_at, case.status == 'fixed')
    history = select(EventDisposition.event_id, EventDisposition.status)
    if visible_asset_ids is not None:
        history = history.where(disposition_scope(session.get_bind().dialect.name, visible_asset_ids))
    latest = {item.event_id: item for item in session.execute(
        history.order_by(EventDisposition.id)
    )}
    for event in events:
        disposition = latest.get(event['id'])
        if disposition:
            event['status'] = disposition.status
    return sorted(events, key=lambda item: str(item['occurred_at']), reverse=True)
