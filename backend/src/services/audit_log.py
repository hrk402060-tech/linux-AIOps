from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from typing import Any

from sqlalchemy import Select, String, and_, case, func, select, true, union_all
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.services.audit_log_sources import sources


logger = logging.getLogger(__name__)
SUMMARY = ("authentication_total", "login_succeeded", "login_failed", "locked", "mfa_failed")


@dataclass(frozen=True)
class AuditFilters:
    source: str | None = None
    operator: str | None = None
    action: str | None = None
    client_ip: str | None = None
    failure_reason: str | None = None
    login_success: bool | None = None
    since: datetime | None = None
    until: datetime | None = None

    @property
    def login_only(self) -> bool:
        return any(v is not None for v in (self.client_ip, self.failure_reason, self.login_success))


def _utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _operator_match(session: Session, column: Any, value: str) -> Any:
    dialect = session.connection().dialect
    if dialect.name == "sqlite":
        # SQLite lower() only handles ASCII. Register once per pooled connection.
        conn = session.connection()
        if not conn.info.get("audit_casefold"):
            conn.connection.driver_connection.create_function(
                "audit_casefold", 1, lambda text: str(text).casefold(), deterministic=True,
            )
            conn.info["audit_casefold"] = True
        folded = func.audit_casefold(column, type_=String())
        return folded.contains(value.casefold(), autoescape=True)
    if dialect.name == "postgresql" and (dialect.server_version_info or ()) >= (18,):
        folded = func.casefold(column.collate("pg_unicode_fast"), type_=String())
        return folded.contains(value.casefold(), autoescape=True)
    # PostgreSQL 16 lacks casefold(). lower() alone never expands a sharp s.
    folded = func.replace(func.lower(column), "ß", "ss", type_=String())
    return folded.contains(value.lower().replace("ß", "ss"), autoescape=True)


def _filtered(session: Session, query: Select[Any], filters: AuditFilters) -> Select[Any]:
    columns = query.selected_columns
    if filters.source in {"cmdb_change", "platform_setting"}:
        query = query.where(columns.source == filters.source)
    if filters.operator:
        query = query.where(_operator_match(session, columns.operator, filters.operator.strip()))
    if filters.action:
        query = query.where(columns.action == filters.action)
    if filters.since:
        query = query.where(columns.occurred_at >= _utc(filters.since))
    if filters.until:
        query = query.where(columns.occurred_at <= _utc(filters.until))
    if filters.client_ip is not None:
        query = query.where(func.lower(columns.target) == filters.client_ip.strip().lower())
    if filters.failure_reason is not None:
        query = query.where(columns.action == "login_failed",
                            func.lower(columns.detail) == filters.failure_reason.strip().lower())
    if filters.login_success is not None:
        expected = "login_succeeded" if filters.login_success else "login_failed"
        query = query.where(columns.action == expected)
    return query


def _page(queries: list[Select[Any]], offset: int, size: int) -> Select[Any]:
    # A single snapshot for page and totals, even if the requested page is empty.
    rows = union_all(*queries).cte("audit_rows")
    c = rows.c
    auth = c.source == "authentication"
    metrics = (
        auth, and_(auth, c.action == "login_succeeded"), and_(auth, c.action == "login_failed"),
        and_(auth, c.detail == "locked"),
        and_(auth, c.detail.in_(("mfa_required", "mfa_setup_required", "invalid_mfa"))),
    )
    totals = select(func.count().label("total"), *(
        func.count(case((condition, 1))).label(key)
        for condition, key in zip(metrics, SUMMARY, strict=True)
    )).select_from(rows).subquery()
    page = select(rows).order_by(
        c.occurred_at.is_(None), c.occurred_at.desc(), c.id.desc(),
    ).limit(size).offset(offset).subquery()
    return select(totals, page).select_from(totals.outerjoin(page, true())).order_by(
        page.c.occurred_at.is_(None), page.c.occurred_at.desc(), page.c.id.desc(),
    )


def _entry(row: RowMapping) -> dict[str, object]:
    item = {key: row[key] for key in ("id", "source", "action", "operator", "target", "detail")}
    if item["source"] == "asset_lifecycle":
        item["id"] = f"{item['id']}:{row['occurred_at'].isoformat()}"
    # Keep the legacy sentinel out of SQL. A timezone west of UTC can push year 1 into BC.
    item["occurred_at"] = _utc(row["occurred_at"] or datetime.min)
    return item


def list_entries(
    session: Session, filters: AuditFilters, page: int, page_size: int, *,
    visible_asset_ids: set[str] | None, include_kubernetes: bool,
) -> dict[str, object]:
    source = "authentication" if filters.login_only else filters.source
    queries = [_filtered(session, query, filters) for query in sources(
        source, session.get_bind().dialect.name, visible_asset_ids, include_kubernetes,
    )]
    if not queries or (filters.source and source != filters.source):
        return {"total": 0, "items": [], "summary": dict.fromkeys(SUMMARY, 0)}
    statement = _page(queries, (page - 1) * page_size, page_size)
    try:
        result = session.execute(statement).mappings().all()
    except SQLAlchemyError as exc:
        logger.error("Audit query failed: %s", type(exc).__name__)
        raise
    return {
        "total": result[0]["total"],
        "items": [_entry(row) for row in result if row["id"] is not None],
        "summary": {key: result[0][key] for key in SUMMARY},
    }
