from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.selectable import ScalarSelect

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
from src.models.vulnerability import VulnerabilityCase
from src.services import dashboard_attention
from src.services.cmdb_access import for_asset_ids
from src.services.dashboard_access import DashboardScope
from src.services.dashboard_queries import DashboardRows
from src.services.dashboard_tasks import task_summary

ATTENTION_PREVIEW_LIMIT = 12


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
    monitoring_interval_seconds: int,
) -> dict[str, object]:
    items, counts = dashboard_attention.get_page(
        session, scope, 0, ATTENTION_PREVIEW_LIMIT, overview=True,
        monitoring_interval_seconds=monitoring_interval_seconds,
    )
    total = counts.pop("total")
    pending = select(func.count(VulnerabilityCase.id)).where(
        VulnerabilityCase.status == "pending_verification"
    )
    if scope.asset_ids is not None:
        pending = pending.where(VulnerabilityCase.asset_id.in_(scope.asset_ids))
    return {
        "operations": {
            **counts, **task_summary(session, scope, scans),
            "pending_verification": session.scalar(pending),
        },
        "attention_items": items,
        "attention_total": total,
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
