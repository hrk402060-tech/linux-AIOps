"""One authorized queue for the operations preview, counts and filtered pages."""

import logging
from typing import Any

from sqlalchemy import Select, and_, case, func, literal, null, or_, select, true, union_all
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.sql.selectable import CTE, Subquery

from src.models.alert import Alert
from src.models.asset import Asset, AssetLifecycleStatus
from src.models.incident import Incident
from src.models.monitoring import MonitoringAlertState
from src.models.probes import HttpProbe, HttpProbeRun
from src.services.dashboard_access import ACTIVE_WORKFLOW_STATUSES, AttentionKind, DashboardScope
from src.services.dashboard_tasks import failed_task_queries
from src.services.probe_access import scope_context

logger = logging.getLogger(__name__)
TARGETS = {
    "alert": "alerts", "incident": "incidents", "monitoring": "observability",
    "probe": "probes", "task": "automation",
}
PRIORITIES = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def _workflow(scope: DashboardScope, model: type[Alert | Incident]) -> Select[Any]:
    kind = "incident" if model is Incident else "alert"
    statement = select(model).join(Asset, Asset.id == model.asset_id).where(
        model.status.in_(ACTIVE_WORKFLOW_STATUSES),
        Asset.lifecycle_status == AssetLifecycleStatus.ENABLED,
    )
    if model is Incident:
        statement = scope.incidents(statement)
    elif (allowed := scope.asset_filter) is not None:
        statement = statement.where(model.asset_id.in_(allowed))
    return statement.with_only_columns(
        model.id, literal(kind).label("kind"), model.title, model.severity, model.status,
        model.updated_at.label("occurred_at"), model.asset_id, model.asset_name,
        null().label("detail"), null().label("last_value"), null().label("threshold"),
    )


def _monitoring(scope: DashboardScope) -> Select[Any]:
    state = MonitoringAlertState
    # Once bridged, the actionable alert represents this exact asset and metric.
    bridged = select(Alert.id).where(
        Alert.asset_id == state.asset_id,
        Alert.source_type == "platform_monitoring",
        Alert.source_key == state.asset_id + ":" + state.metric,
        Alert.status.in_(ACTIVE_WORKFLOW_STATUSES),
    ).exists()
    statement = select(
        state.id, literal("monitoring").label("kind"), state.metric.label("title"),
        literal("medium").label("severity"), state.status, state.triggered_at.label("occurred_at"),
        state.asset_id, Asset.name.label("asset_name"), null().label("detail"),
        state.last_value, state.threshold,
    ).join(Asset, Asset.id == state.asset_id).where(
        Asset.lifecycle_status == AssetLifecycleStatus.ENABLED, state.status == "triggered", ~bridged,
    )
    if (allowed := scope.asset_filter) is not None:
        statement = statement.where(state.asset_id.in_(allowed))
    return statement


def _probes(scope: DashboardScope, include_all: bool) -> Select[Any]:
    # Rank authorized evidence before checking the latest outcome, never just the latest failure.
    run = HttpProbeRun
    allowed = scope.asset_filter
    ranked = scope_context(select(run), run, allowed).with_only_columns(
        run.id, run.probe_id, run.status, run.error_code, run.checked_at,
        func.row_number().over(
            partition_by=run.probe_id, order_by=(run.checked_at.desc(), run.id.desc()),
        ).label("position"),
    ).subquery()
    latest = ranked.c
    statement = scope_context(select(HttpProbe), HttpProbe, allowed).join(
        Asset, Asset.id == HttpProbe.asset_id,
    ).outerjoin(
        ranked, and_(latest.probe_id == HttpProbe.id, latest.position == 1),
    ).where(
        HttpProbe.status == "active", Asset.lifecycle_status == AssetLifecycleStatus.ENABLED,
    )
    if not include_all:
        statement = statement.where(latest.status != "healthy")
    return statement.with_only_columns(
        latest.id, literal("probe").label("kind"), HttpProbe.name.label("title"),
        literal("high").label("severity"), latest.status, latest.checked_at.label("occurred_at"),
        HttpProbe.asset_id, null().label("asset_name"), latest.error_code.label("detail"),
        null().label("last_value"), null().label("threshold"),
    )


def _sources(scope: DashboardScope, kind: AttentionKind | None, overview: bool) -> CTE:
    queries: list[Select[Any]] = []
    if kind in (None, "monitoring"):
        queries.append(_monitoring(scope))
    if kind in (None, "alert"):
        queries.append(_workflow(scope, Alert))
    if kind in (None, "incident"):
        queries.append(_workflow(scope, Incident))
    if kind in (None, "probe"):
        queries.append(_probes(scope, overview))
    if kind in (None, "task"):
        queries.extend(failed_task_queries(scope))
    return union_all(*queries).cte("attention")


def _order(rows: CTE | Subquery) -> tuple[Any, ...]:
    c = rows.c
    return (
        case(PRIORITIES, value=c.severity, else_=len(PRIORITIES)),
        c.occurred_at.is_(None), c.occurred_at.desc(), c.kind, c.id.desc(),
        # A task ID is unique within its own task table.
        case((c.kind == "task", c.detail)),
    )


def _page_query(
    scope: DashboardScope, offset: int, limit: int, kind: AttentionKind | None, overview: bool,
) -> tuple[Select[Any], tuple[str, ...]]:
    rows = _sources(scope, kind, overview)
    c = rows.c
    pending = select(rows)
    totals = select(func.count().label("total")).select_from(rows)
    if overview:
        # Count all probes in this same snapshot, but only failures belong in the queue.
        probe = c.kind == "probe"
        actionable = or_(~probe, c.status != "healthy")
        pending = pending.where(actionable)
        severe = c.severity.in_(("critical", "high"))
        metrics = {
            "total": actionable,
            "active_alerts": c.kind.in_(("alert", "monitoring")),
            "severe_alerts": and_(c.kind == "alert", severe),
            "active_incidents": c.kind == "incident",
            "severe_incidents": and_(c.kind == "incident", severe),
            "failed_tasks": c.kind == "task",
            "active_probes": probe,
            "failing_probes": and_(probe, c.status != "healthy"),
            "unobserved_probes": and_(probe, c.id.is_(None)),
        }
        totals = totals.with_only_columns(*(
            func.count(case((condition, 1))).label(key) for key, condition in metrics.items()
        ))
    summary = totals.subquery()
    page = pending.order_by(*_order(rows)).limit(limit).offset(offset).subquery()
    # An out-of-range page still carries the true total without a second read.
    statement = select(summary, page).select_from(summary.outerjoin(page, true())).order_by(*_order(page))
    return statement, tuple(summary.c.keys())


def _item(row: RowMapping) -> dict[str, object]:
    item = {key: row[key] for key in (
        "id", "kind", "title", "severity", "status", "occurred_at", "asset_id", "asset_name",
    )}
    item["target"] = TARGETS[row["kind"]]
    if row["kind"] == "monitoring":
        item["title"] = f"{row['asset_name']} · {row['title']}"
        item["detail"] = f"{row['last_value']:.1f} / {row['threshold']:.1f}"
    elif row["kind"] in ("alert", "incident"):
        item["detail"] = f"{row['asset_name']} · {row['status']}"
    else:
        item["detail"] = row["detail"] or row["status"]
    return item


def get_page(
    session: Session, scope: DashboardScope, offset: int, limit: int,
    kind: AttentionKind | None = None, *, overview: bool = False,
) -> tuple[list[dict[str, object]], dict[str, int]]:
    statement, count_keys = _page_query(scope, offset, limit, kind, overview)
    try:
        rows = session.execute(statement).mappings().all()
    except SQLAlchemyError as exc:
        logger.error("Dashboard attention read failed: %s", type(exc).__name__)
        raise
    counts = {key: int(rows[0][key]) for key in count_keys}
    return [_item(row) for row in rows if row["id"] is not None], counts
