from datetime import datetime, timezone

from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session, load_only
from sqlalchemy.sql.selectable import ScalarSelect

from src.models.alert import Alert
from src.models.asset import Asset, AssetLifecycleStatus
from src.models.cmdb import (
    CmdbApplication,
    CmdbBusiness,
    CmdbLifecycle,
    CmdbService,
    CmdbServiceApi,
    CmdbServiceAsset,
    ServiceAssetStatus,
)
from src.models.incident import Incident
from src.models.monitoring import MonitoringAlertState
from src.models.probes import HttpProbe, HttpProbeRun
from src.models.vulnerability import VulnerabilityCase
from src.services.cmdb_access import for_asset_ids
from src.services.dashboard_access import DashboardScope
from src.services.dashboard_queries import DashboardRows
from src.services.dashboard_tasks import failed_task_attention, task_summary
from src.services.probe_access import scope_context

ACTIVE_WORKFLOW_STATUSES = {"open", "acknowledged", "in_progress"}


def get_service_snapshot(
    session: Session, scope: DashboardScope, monitoring_interval_seconds: int,
    rows: DashboardRows,
) -> dict[str, object]:
    return {
        "catalog": _catalog_summary(session, scope, rows),
        "service_health": _service_health(session, scope, monitoring_interval_seconds, rows),
    }


def get_operations_snapshot(
    session: Session, scope: DashboardScope, scans: dict[str, int],
) -> dict[str, object]:
    probe_summary, probe_attention = _probe_snapshot(session, scope)
    return {
        "operations": _operations(session, probe_summary, scope, scans),
        "attention_items": _attention_items(session, probe_attention, scope),
    }


def _catalog_summary(
    session: Session, scope: DashboardScope, rows: DashboardRows,
) -> dict[str, int]:
    linked = (
        select(func.count(func.distinct(CmdbServiceAsset.asset_id)))
        .join(CmdbService, CmdbService.id == CmdbServiceAsset.service_id)
        .join(CmdbApplication, CmdbApplication.id == CmdbService.application_id)
        .join(CmdbBusiness, CmdbBusiness.id == CmdbApplication.business_id)
        .join(Asset, Asset.id == CmdbServiceAsset.asset_id)
        .where(
            CmdbServiceAsset.status == ServiceAssetStatus.ACTIVE,
            Asset.lifecycle_status != AssetLifecycleStatus.ARCHIVED,
            CmdbService.lifecycle_status == CmdbLifecycle.ACTIVE,
            CmdbApplication.lifecycle_status == CmdbLifecycle.ACTIVE,
            CmdbBusiness.lifecycle_status == CmdbLifecycle.ACTIVE,
            *(() if scope.asset_ids is None else (Asset.id.in_(scope.asset_ids),)),
        )
    ).scalar_subquery()
    catalog = for_asset_ids(session, scope.asset_ids)
    businesses, applications, services, apis, linked_assets = session.execute(select(
        _active_count(CmdbBusiness, catalog.business_ids),
        _active_count(CmdbApplication, catalog.application_ids),
        _active_count(CmdbService, catalog.service_ids),
        _active_count(CmdbServiceApi, catalog.api_ids),
        linked,
    )).one()
    return {
        "businesses": businesses, "applications": applications,
        "services": services, "apis": apis,
        "linked_assets": linked_assets,
        "unlinked_assets": max(len(rows.assets) - linked_assets, 0),
    }


def _active_count(
    model: type[CmdbBusiness | CmdbApplication | CmdbService | CmdbServiceApi],
    ids: frozenset[str] | None,
) -> ScalarSelect[int]:
    statement = select(func.count(model.id)).where(model.lifecycle_status == CmdbLifecycle.ACTIVE)
    if ids is not None:
        statement = statement.where(model.id.in_(ids))
    return statement.scalar_subquery()


def _service_health(
    session: Session, scope: DashboardScope, monitoring_interval_seconds: int,
    rows: DashboardRows,
) -> dict[str, object]:
    from src.services import observability

    snapshot = observability.get_services(
        session,
        visible_asset_ids=scope.asset_ids,
        monitoring_interval_seconds=monitoring_interval_seconds,
        dashboard_rows=rows,
    )
    return {
        "summary": snapshot["summary"],
        "services": list(snapshot["services"])[:8],
    }


def _operations(
    session: Session, probe_summary: dict[str, int], scope: DashboardScope,
    scans: dict[str, int],
) -> dict[str, int]:
    alerts, severe_alerts = _workflow_counts(session, Alert, scope)
    incidents, severe_incidents = _workflow_counts(session, Incident, scope)
    monitoring = select(func.count(MonitoringAlertState.id)).join(
        Asset, Asset.id == MonitoringAlertState.asset_id
    ).where(
        MonitoringAlertState.status == "triggered",
        Asset.lifecycle_status == AssetLifecycleStatus.ENABLED,
    )
    pending = select(func.count(VulnerabilityCase.id)).where(
        VulnerabilityCase.status == "pending_verification"
    )
    if scope.asset_ids is not None:
        monitoring = monitoring.where(MonitoringAlertState.asset_id.in_(scope.asset_ids))
        pending = pending.where(VulnerabilityCase.asset_id.in_(scope.asset_ids))
    triggered, verification = session.execute(select(
        monitoring.scalar_subquery(), pending.scalar_subquery(),
    )).one()
    return {
        "active_alerts": alerts + triggered, "severe_alerts": severe_alerts,
        "active_incidents": incidents, "severe_incidents": severe_incidents,
        **task_summary(session, scope, scans),
        **probe_summary,
        "pending_verification": verification,
    }


def _workflow_counts(
    session: Session, model: type[Alert | Incident], scope: DashboardScope,
) -> tuple[int, int]:
    statement = select(model).join(Asset, Asset.id == model.asset_id).where(
        model.status.in_(ACTIVE_WORKFLOW_STATUSES),
        Asset.lifecycle_status == AssetLifecycleStatus.ENABLED,
    )
    if model is Incident:
        statement = scope.incidents(statement)
    elif scope.asset_ids is not None:
        statement = statement.where(model.asset_id.in_(scope.asset_ids))
    active, severe = session.execute(statement.with_only_columns(
        func.count(model.id),
        func.count(case((model.severity.in_(("critical", "high")), 1))),
    )).one()
    return active, severe


def _probe_snapshot(
    session: Session, scope: DashboardScope,
) -> tuple[dict[str, int], list[dict[str, object]]]:
    ranked_runs = scope_context(select(
        HttpProbeRun.id.label("run_id"),
        HttpProbeRun.probe_id.label("probe_id"),
        func.row_number().over(
            partition_by=HttpProbeRun.probe_id,
            order_by=(HttpProbeRun.checked_at.desc(), HttpProbeRun.id.desc()),
        ).label("position"),
    ), HttpProbeRun, scope.asset_ids).subquery()
    statement = scope_context(
        select(HttpProbe, HttpProbeRun)
        .join(Asset, Asset.id == HttpProbe.asset_id)
        .outerjoin(
            ranked_runs,
            and_(ranked_runs.c.probe_id == HttpProbe.id, ranked_runs.c.position == 1),
        )
        .outerjoin(HttpProbeRun, HttpProbeRun.id == ranked_runs.c.run_id)
        .where(
            HttpProbe.status == "active",
            Asset.lifecycle_status == AssetLifecycleStatus.ENABLED,
        )
        .order_by(HttpProbe.created_at.desc(), HttpProbe.id.desc())
        .limit(500), HttpProbe, scope.asset_ids,
    )
    rows = session.execute(statement).all()
    attention = [
        {
            "id": run.id, "kind": "probe", "title": probe.name,
            "detail": run.error_code or run.status, "severity": "high",
            "status": run.status, "occurred_at": run.checked_at,
            "asset_id": probe.asset_id, "asset_name": None, "target": "probes",
        }
        for probe, run in rows if run is not None and run.status != "healthy"
    ]
    return ({
        "active_probes": len(rows),
        "failing_probes": len(attention),
        "unobserved_probes": sum(run is None for _, run in rows),
    }, attention)


def _attention_items(
    session: Session, probe_attention: list[dict[str, object]], scope: DashboardScope,
) -> list[dict[str, object]]:
    items = [*probe_attention]
    items.extend(_alert_attention(session, scope))
    items.extend(_monitoring_attention(session, scope))
    items.extend(_incident_attention(session, scope))
    items.extend(failed_task_attention(session, scope))
    items.sort(key=lambda item: _aware(item.get("occurred_at")), reverse=True)
    return items[:12]


def _alert_attention(session: Session, scope: DashboardScope) -> list[dict[str, object]]:
    rows = session.scalars(
        select(Alert).options(load_only(
            Alert.id, Alert.title, Alert.asset_name, Alert.status, Alert.severity,
            Alert.updated_at, Alert.asset_id,
        )).join(Asset, Asset.id == Alert.asset_id).where(
            Alert.status.in_(ACTIVE_WORKFLOW_STATUSES),
            Asset.lifecycle_status == AssetLifecycleStatus.ENABLED,
            *(() if scope.asset_ids is None else (Alert.asset_id.in_(scope.asset_ids),)),
        ).order_by(Alert.updated_at.desc()).limit(8)
    )
    return [{
        "id": item.id, "kind": "alert", "title": item.title,
        "detail": f"{item.asset_name} · {item.status}",
        "severity": item.severity, "status": item.status,
        "occurred_at": item.updated_at, "asset_id": item.asset_id,
        "asset_name": item.asset_name, "target": "alerts",
    } for item in rows]


def _monitoring_attention(session: Session, scope: DashboardScope) -> list[dict[str, object]]:
    rows = session.execute(
        select(MonitoringAlertState, Asset.name).join(
            Asset, Asset.id == MonitoringAlertState.asset_id
        ).where(
            MonitoringAlertState.status == "triggered",
            Asset.lifecycle_status == AssetLifecycleStatus.ENABLED,
            *(() if scope.asset_ids is None else (MonitoringAlertState.asset_id.in_(scope.asset_ids),)),
        ).order_by(MonitoringAlertState.triggered_at.desc()).limit(8)
    ).all()
    return [{
        "id": item.id, "kind": "monitoring",
        "title": f"{name} · {item.metric}",
        "detail": f"{item.last_value:.1f} / {item.threshold:.1f}",
        "severity": "medium", "status": item.status,
        "occurred_at": item.triggered_at, "asset_id": item.asset_id,
        "asset_name": name, "target": "observability",
    } for item, name in rows]


def _incident_attention(session: Session, scope: DashboardScope) -> list[dict[str, object]]:
    rows = session.scalars(
        scope.incidents(select(Incident).options(load_only(
            Incident.id, Incident.title, Incident.asset_name, Incident.status,
            Incident.severity, Incident.updated_at, Incident.asset_id,
        )).join(Asset, Asset.id == Incident.asset_id).where(
            Incident.status.in_(ACTIVE_WORKFLOW_STATUSES),
            Asset.lifecycle_status == AssetLifecycleStatus.ENABLED,
        )).order_by(Incident.updated_at.desc()).limit(8)
    )
    return [{
        "id": item.id, "kind": "incident", "title": item.title,
        "detail": f"{item.asset_name} · {item.status}",
        "severity": item.severity, "status": item.status,
        "occurred_at": item.updated_at, "asset_id": item.asset_id,
        "asset_name": item.asset_name, "target": "incidents",
    } for item in rows]


def _aware(value: object) -> datetime:
    if not isinstance(value, datetime):
        return datetime.min.replace(tzinfo=timezone.utc)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
