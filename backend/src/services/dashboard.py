from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session, load_only

from src.models.asset import Asset, AssetLifecycleStatus
from src.models.cmdb import (
    CmdbApplication, CmdbBusiness, CmdbService, CmdbServiceAsset,
    CmdbLifecycle, ServiceAssetStatus,
)
from src.models.knowledge import KnowledgeRelease
from src.models.monitoring import MonitoringAlertState, MonitoringPolicy, MonitoringSnapshot
from src.models.scan_task import ScanStatus, ScanTask
from src.models.vulnerability import VulnerabilityFinding
from src.services import dashboard_platform
from src.services import knowledge_coverage
from src.services.dashboard_access import RECENT_SCAN_LIMIT, DashboardScope, DashboardSection, resolve_scope
from src.services.scan_task_lifecycle import not_removed
from src.services.dashboard_queries import DashboardRows, read_dashboard_rows
from src.services.monitoring_rules import metric_value
from src.services.observability import freshness_threshold_seconds

KNOWLEDGE_STALE_AFTER = timedelta(hours=24)
DEFAULT_THRESHOLDS = {"cpu": 85.0, "memory": 85.0, "disk": 85.0}
MONITORING_DETAIL_LIMIT = 100


def get_monitoring_summary(
    session: Session, visible_asset_ids: set[str] | None, monitoring_interval_seconds: int,
) -> dict[str, object]:
    rows = read_dashboard_rows(session, visible_asset_ids)
    return {
        "assets": _asset_summary(rows),
        "monitoring_assets": _monitoring_assets(
            session, rows, monitoring_interval_seconds,
            _resource_thresholds(session, rows.assets[:MONITORING_DETAIL_LIMIT]),
        ),
        "resource_trends": _resource_trends(session, visible_asset_ids),
        "monitoring_mode": "ssh_agentless_near_realtime",
    }


def get_snapshot(
    session: Session, visible_asset_ids: set[str] | None = None,
    monitoring_interval_seconds: int = 300, *, section: DashboardSection | None = None,
) -> dict[str, object]:
    scope = resolve_scope(session, visible_asset_ids, section)
    result: dict[str, object] = {}
    if section in (None, "history"):
        result.update(knowledge=_knowledge_summary(session), recent_scans=_recent_scans(session, scope))
        if section == "history":
            return result
    if section in (None, "operations"):
        scans = _scan_summary(session, scope)
        result.update(dashboard_platform.get_operations_snapshot(session, scope, scans))
        result["active_alerts"] = _active_alerts(session, scope)
        if section == "operations":
            return result
        result["scans"] = scans
    rows = read_dashboard_rows(session, scope.asset_ids)
    result.update(
        assets=_asset_summary(rows), vulnerabilities=_vulnerability_summary(rows.findings),
        resource_trends=_resource_trends(session, scope.asset_ids),
        **dashboard_platform.get_service_snapshot(session, scope, monitoring_interval_seconds, rows),
    )
    if section == "services":
        return result
    thresholds = _resource_thresholds(session, rows.assets)
    return {
        **result, "affected_assets": _affected_assets(rows.counts),
        "resource_alerts": _resource_alert_summary(rows, thresholds),
        "monitoring_mode": "ssh_agentless_near_realtime",
        "monitoring_assets": _monitoring_assets(
            session, rows, monitoring_interval_seconds, thresholds, scope=scope,
        ),
    }


def _asset_summary(rows: DashboardRows) -> dict[str, int]:
    assets, latest = rows.assets, rows.snapshots
    enabled = [item for item in assets if item.lifecycle_status == AssetLifecycleStatus.ENABLED]
    return {
        "total": len(assets),
        "online": sum(latest.get(item.id) is not None and latest[item.id].status == "online" for item in enabled),
        "offline": sum(latest.get(item.id) is not None and latest[item.id].status == "offline" for item in enabled),
        "unknown": sum(item.id not in latest or latest[item.id].status not in {"online", "offline"} for item in enabled),
        "disabled": sum(item.lifecycle_status == AssetLifecycleStatus.DISABLED for item in assets),
    }


def _vulnerability_summary(findings: list[VulnerabilityFinding]) -> dict[str, int]:
    severity = {level: sum(item.severity == level for item in findings) for level in ("critical", "high", "medium", "low")}
    conclusions = {kind: sum(item.conclusion == kind for item in findings) for kind in ("confirmed", "manual_confirmation")}
    return {
        "total": sum(int(value) for value in severity.values()), "critical": int(severity.get("critical", 0)),
        "high": int(severity.get("high", 0)), "medium": int(severity.get("medium", 0)), "low": int(severity.get("low", 0)),
        "confirmed": int(conclusions.get("confirmed", 0)), "manual_confirmation": int(conclusions.get("manual_confirmation", 0)),
        "pending": len(findings),
    }


def _scan_summary(session: Session, scope: DashboardScope) -> dict[str, int]:
    counts = dict(session.execute(scope.tasks(ScanTask).with_only_columns(ScanTask.status, func.count(ScanTask.id)).where(ScanTask.archived.is_(False), not_removed()).group_by(ScanTask.status)).all())
    queued = int(counts.get(ScanStatus.QUEUED, 0))
    completed, failed = int(counts.get(ScanStatus.COMPLETED, 0)), int(counts.get(ScanStatus.FAILED, 0))
    terminal = completed + failed
    running = sum(int(counts.get(status, 0)) for status in (ScanStatus.SCANNING, ScanStatus.AGGREGATING))
    return {
        "total": sum(int(value) for value in counts.values()), "queued": queued,
        "running": running, "completed": completed, "failed": failed,
        "success_rate": round(completed * 100 / terminal) if terminal else 0,
    }


def _knowledge_summary(session: Session) -> dict[str, object]:
    active = session.scalar(select(KnowledgeRelease).where(KnowledgeRelease.status == "active").order_by(KnowledgeRelease.activated_at.desc()).limit(1))
    last_sync_status, sources = knowledge_coverage.read_health(session)
    health_counts = {
        health: sum(status == health for status, _ in sources)
        for health in ("healthy", "stale", "failed", "never_synced")
    }
    successful_times = [when for _, when in sources if when is not None]
    synced_at = max(successful_times, default=None)
    freshness = _knowledge_freshness(health_counts, len(sources))
    return {
        "active_version": active.version if active else None,
        "active_advisory_count": active.advisory_count if active else 0,
        "last_sync_status": last_sync_status,
        "last_sync_at": synced_at,
        "freshness": freshness,
        "stale": freshness != "正常",
        "source_count": len(sources),
        "healthy_source_count": health_counts["healthy"],
        "stale_source_count": health_counts["stale"],
        "failed_source_count": health_counts["failed"],
        "never_synced_source_count": health_counts["never_synced"],
    }


def _knowledge_freshness(counts: dict[str, int], total: int) -> str:
    if total == 0:
        return "未配置"
    if counts["healthy"] == total:
        return "正常"
    if counts["failed"]:
        return "同步失败"
    if counts["never_synced"] == total:
        return "未同步"
    if counts["never_synced"]:
        return "未完整同步"
    return "数据陈旧"


def _recent_scans(session: Session, scope: DashboardScope) -> list[dict[str, object]]:
    tasks = session.scalars(
        scope.tasks(ScanTask).options(load_only(
            ScanTask.id, ScanTask.name, ScanTask.scan_type, ScanTask.status, ScanTask.progress,
            ScanTask.result_summary, ScanTask.findings, ScanTask.created_at,
        )).where(ScanTask.archived.is_(False), not_removed())
        .order_by(ScanTask.created_at.desc(), ScanTask.id).limit(RECENT_SCAN_LIMIT)
    )
    return [{
        "id": task.id, "name": task.name, "scan_type": task.scan_type.value,
        "status": task.status.value, "progress": task.progress,
        "finding_count": _finding_count(task), "created_at": task.created_at,
    } for task in tasks]


def _finding_count(task: ScanTask) -> int:
    summary = task.result_summary if isinstance(task.result_summary, dict) else {}
    count = summary.get("total_findings")
    if isinstance(count, int | float) and count >= 0:
        return int(count)
    return len(task.findings or [])


def _affected_assets(grouped: dict[str, dict[str, object]]) -> list[dict[str, object]]:
    return sorted(grouped.values(), key=lambda item: int(item["total"]), reverse=True)[:5]


def _resource_thresholds(session: Session, assets: list[Asset]) -> dict[str, dict[str, float]]:
    if not assets:
        return {}
    policies = session.execute(select(
        MonitoringPolicy.asset_id, MonitoringPolicy.cpu_threshold,
        MonitoringPolicy.memory_threshold, MonitoringPolicy.disk_threshold,
    ).where(MonitoringPolicy.asset_id.in_([asset.id for asset in assets])))
    return {
        asset_id: {"cpu": cpu, "memory": memory, "disk": disk}
        for asset_id, cpu, memory, disk in policies
    }


def _monitoring_assets(
    session: Session, data: DashboardRows, monitoring_interval_seconds: int,
    thresholds: dict[str, dict[str, float]], *,
    scope: DashboardScope | None = None,
) -> list[dict[str, object]]:
    assets, latest = data.assets[:MONITORING_DETAIL_LIMIT], data.snapshots
    if not assets:
        return []
    enabled_ids = [item.id for item in assets if item.lifecycle_status == AssetLifecycleStatus.ENABLED]
    alerts = dict(session.execute(
        select(MonitoringAlertState.asset_id, func.count(MonitoringAlertState.id))
        .where(
            MonitoringAlertState.status == "triggered",
            MonitoringAlertState.asset_id.in_(enabled_ids),
        )
        .group_by(MonitoringAlertState.asset_id)
    ).all())
    finding_counts = data.counts
    service_context = _service_context(session, [item.id for item in assets]) if scope else {}
    scans = session.execute(
        scope.tasks(ScanTask).with_only_columns(ScanTask.asset_ids, ScanTask.created_at)
        .where(ScanTask.archived.is_(False), not_removed())
        .order_by(ScanTask.created_at.desc()).limit(100)
    ).all() if scope else []
    now = datetime.now(timezone.utc)
    freshness_after = timedelta(
        seconds=freshness_threshold_seconds(monitoring_interval_seconds)
    )
    rows = []
    for asset in assets:
        snapshot = latest.get(asset.id)
        lifecycle = asset.lifecycle_status.value
        enabled = asset.lifecycle_status == AssetLifecycleStatus.ENABLED
        metrics = dict(snapshot.metrics) if snapshot and enabled else {}
        status = snapshot.status if snapshot and enabled else "disabled" if not enabled else "uncollected"
        vulnerabilities = finding_counts.get(asset.id, {"critical": 0, "high": 0, "total": 0})
        rows.append({
            "asset_id": asset.id, "asset_name": asset.name, "host": asset.host,
            "lifecycle_status": lifecycle, "connection_status": status, "metrics": metrics,
            "collected_at": snapshot.collected_at if snapshot and enabled else None,
            "stale": bool(snapshot and enabled and now - _aware(snapshot.collected_at) > freshness_after),
            "active_alerts": int(alerts.get(asset.id, 0)), "critical": int(vulnerabilities["critical"]),
            "high": int(vulnerabilities["high"]), "pending_vulnerabilities": int(vulnerabilities["total"]),
            "recent_scan_at": next((item.created_at for item in scans if asset.id in item.asset_ids), None),
            "cmdb_services": service_context.get(asset.id, []),
            "thresholds": thresholds.get(asset.id, DEFAULT_THRESHOLDS),
        })
    rows.sort(key=lambda item: (int(item["active_alerts"]), int(item["critical"]), int(item["high"])), reverse=True)
    return rows


def _service_context(session: Session, asset_ids: list[str]) -> dict[str, list[dict[str, str]]]:
    if not asset_ids:
        return {}
    rows = session.execute(select(CmdbServiceAsset, CmdbService, CmdbApplication, CmdbBusiness).join(CmdbService, CmdbService.id == CmdbServiceAsset.service_id).join(CmdbApplication, CmdbApplication.id == CmdbService.application_id).join(CmdbBusiness, CmdbBusiness.id == CmdbApplication.business_id).where(CmdbServiceAsset.asset_id.in_(asset_ids), CmdbServiceAsset.status == ServiceAssetStatus.ACTIVE, CmdbService.lifecycle_status == CmdbLifecycle.ACTIVE, CmdbApplication.lifecycle_status == CmdbLifecycle.ACTIVE, CmdbBusiness.lifecycle_status == CmdbLifecycle.ACTIVE).order_by(CmdbBusiness.name, CmdbApplication.name, CmdbService.name)).all()
    grouped: dict[str, list[dict[str, str]]] = {}
    for relation, service, application, business in rows:
        grouped.setdefault(relation.asset_id, []).append({"business_id": business.id, "business_name": business.name, "application_id": application.id, "application_name": application.name, "service_id": service.id, "service_name": service.name, "service_type": service.service_type, "relation_role": relation.relation_role})
    return grouped


def _resource_alert_summary(
    rows: DashboardRows, thresholds: dict[str, dict[str, float]],
) -> dict[str, int]:
    result = {"cpu": 0, "memory": 0, "disk": 0}
    for asset in rows.assets:
        snapshot = rows.snapshots.get(asset.id)
        if asset.lifecycle_status != AssetLifecycleStatus.ENABLED or not snapshot or snapshot.status != "online":
            continue
        limits = thresholds.get(asset.id, DEFAULT_THRESHOLDS)
        for name in result:
            value = metric_value(snapshot.metrics, name)
            result[name] += int(value is not None and value > limits[name])
    return result


def _resource_trends(session: Session, allowed: set[str] | None) -> list[dict[str, object]]:
    current_ids = select(Asset.id).where(
        Asset.lifecycle_status == AssetLifecycleStatus.ENABLED
    )
    if allowed is not None:
        current_ids = current_ids.where(Asset.id.in_(allowed))
    snapshots = session.execute(
        select(MonitoringSnapshot.collected_at, MonitoringSnapshot.metrics)
        .where(MonitoringSnapshot.asset_id.in_(current_ids), MonitoringSnapshot.status == "online")
        .order_by(MonitoringSnapshot.collected_at.desc(), MonitoringSnapshot.id.desc()).limit(24)
    ).all()
    return [{
        "collected_at": item.collected_at,
        "cpu_percent": metric_value(item.metrics, "cpu"),
        "memory_percent": metric_value(item.metrics, "memory"),
        "disk_percent": metric_value(item.metrics, "disk"),
    } for item in reversed(snapshots)]


def _active_alerts(session: Session, scope: DashboardScope) -> list[dict[str, object]]:
    current_ids = select(Asset.id).where(Asset.lifecycle_status == AssetLifecycleStatus.ENABLED)
    if scope.asset_ids is not None:
        current_ids = current_ids.where(Asset.id.in_(scope.asset_ids))
    rows = session.execute(select(MonitoringAlertState, Asset.name).join(Asset, Asset.id == MonitoringAlertState.asset_id).where(MonitoringAlertState.asset_id.in_(current_ids), MonitoringAlertState.status == "triggered").order_by(MonitoringAlertState.triggered_at.desc()).limit(20)).all()
    return [{"asset_id": item.asset_id, "asset_name": name, "metric": item.metric, "value": item.last_value, "threshold": item.threshold, "triggered_at": item.triggered_at} for item, name in rows]


def _aware(value: datetime | None) -> datetime:
    if value is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
