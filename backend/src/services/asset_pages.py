import logging

from sqlalchemy import ColumnElement, Select, case, func, literal, literal_column, select, true
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Load, Session, joinedload

from src.models.asset import Asset, AssetEnvironment, AssetLifecycleStatus, AssetStatus, OsFamily
from src.models.credential import Credential
from src.schemas.asset import AssetListMetrics, AssetPage, AssetResponse

logger = logging.getLogger(__name__)


def credential_summary() -> Load:
    return joinedload(Asset.credential).load_only(
        Credential.id, Credential.name, Credential.username, Credential.credential_type,
        raiseload=True,
    )


def lifecycle_filter(lifecycle: str) -> ColumnElement[bool]:
    if lifecycle == "active":
        return Asset.lifecycle_status != AssetLifecycleStatus.ARCHIVED
    if lifecycle == "all":
        return true()
    try:
        return Asset.lifecycle_status == AssetLifecycleStatus(lifecycle)
    except ValueError as exc:
        raise ValueError("无效的资产生命周期筛选") from exc


def _labels(dialect: str) -> ColumnElement[str]:
    # Search decoded labels in their original order, including phrases spanning two labels.
    if dialect == "postgresql":
        rows = func.json_array_elements_text(Asset.labels).table_valued(
            "value", with_ordinality="ordinality",
        )
        joined = func.string_agg(rows.c.value, aggregate_order_by(literal(" "), rows.c.ordinality))
    elif dialect in {"mysql", "mariadb"}:
        rows = func.json_table(Asset.labels, literal_column(
            "'$[*]' COLUMNS (pos FOR ORDINALITY, label VARCHAR(32) PATH '$')"
        )).table_valued("pos", "label")
        ordered = rows.c.label.op("ORDER BY", precedence=1)(rows.c.pos)
        joined = func.group_concat(ordered.op("SEPARATOR")(literal_column("' '")))
    else:
        rows = func.json_each(Asset.labels).table_valued("key", "value")
        joined = func.group_concat(rows.c.value, " ")
    return select(joined).select_from(rows).correlate(Asset).scalar_subquery()


def _page_query(
    dialect: str, visible: Select[tuple[str]] | None, *, lifecycle: str,
    offset: int, limit: int, query: str, status: AssetStatus | None,
    os_family: OsFamily | None, asset_id: str | None,
) -> Select:
    scope = lifecycle_filter(lifecycle)
    if visible is not None:
        scope &= Asset.id.in_(visible)
    # Historical authentication failures were stored as offline; match the card's display state.
    online = Asset.status == AssetStatus.ONLINE
    message = func.coalesce(Asset.check_message, "")
    unknown = (Asset.status == AssetStatus.UNKNOWN) | (
        ~online & (message.contains("认证失败") | message.contains("凭据"))
    )
    match = true()
    if status is not None:
        match = {AssetStatus.ONLINE: online, AssetStatus.UNKNOWN: unknown,
                 AssetStatus.OFFLINE: ~online & ~unknown}[status]
    if asset_id is not None:
        match &= Asset.id == asset_id
    if os_family is not None:
        match &= Asset.os_family == os_family
    if query:
        text = Asset.name + " " + Asset.host + " " + Asset.group_name + " " + func.coalesce(_labels(dialect), "")
        match &= text.icontains(query, autoescape=True)
    scoped = select(
        Asset.id, Asset.updated_at, online.label("online"), unknown.label("unchecked"),
        (Asset.environment == AssetEnvironment.PRODUCTION).label("production"),
        match.label("matched"),
    ).where(scope).cte("scoped_assets")
    columns = scoped.c
    totals = select(
        func.count().label("total"),
        *(func.count(case((columns[key], 1))).label(key)
          for key in ("online", "production", "unchecked", "matched")),
    ).select_from(scoped).subquery()
    page = select(columns.id, columns.updated_at).where(columns.matched).order_by(
        columns.updated_at.desc(), columns.id.desc(),
    ).offset(offset).limit(limit).subquery()
    # Anchor on the aggregate: an empty or out-of-range page still has accurate totals.
    return (
        select(Asset, totals).select_from(totals).outerjoin(page, true())
        .outerjoin(Asset, Asset.id == page.c.id).options(credential_summary())
        .order_by(page.c.updated_at.desc(), page.c.id.desc())
    )


def read_page(
    session: Session, visible: Select[tuple[str]] | None, *, lifecycle: str,
    offset: int, limit: int, query: str, status: AssetStatus | None,
    os_family: OsFamily | None, asset_id: str | None,
) -> AssetPage:
    statement = _page_query(
        session.get_bind().dialect.name, visible, lifecycle=lifecycle, offset=offset,
        limit=limit, query=query, status=status, os_family=os_family, asset_id=asset_id,
    )
    try:
        rows = session.execute(statement).all()
    except SQLAlchemyError:
        logger.exception("读取资产分页失败")
        raise
    counts = rows[0]
    return AssetPage(
        items=[AssetResponse.model_validate(row.Asset) for row in rows if row.Asset is not None],
        total=counts.matched,
        metrics=AssetListMetrics(
            total=counts.total, online=counts.online, production=counts.production,
            unknown=counts.unchecked,
        ),
    )
