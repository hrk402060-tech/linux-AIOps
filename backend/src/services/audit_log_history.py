"""Database projections for the two append-only JSON audit histories."""
from typing import Any

from sqlalchemy import (
    DateTime, String, case, cast, column, func, literal, literal_column, select,
    true, type_coerce, union_all,
)
from sqlalchemy.dialects import mysql, postgresql
from sqlalchemy.sql import Select
from sqlalchemy.sql.selectable import TableValuedAlias

from src.models.report import ScanReport
from src.models.scan_task import ScanTask
from src.models.vulnerability import VulnerabilityCase, VulnerabilityFinding


def _elements(dialect: str, array: Any) -> tuple[TableValuedAlias, Any, Any]:
    if dialect == "postgresql":
        rows = func.json_array_elements(array).table_valued(
            column("value", postgresql.JSON), with_ordinality="ordinality",
        )
        return rows, rows.c.ordinality - 1, rows.c.value
    if dialect in {"mysql", "mariadb"}:
        rows = func.json_table(
            array, literal_column("'$[*]' COLUMNS (position_id FOR ORDINALITY)"),
        ).table_valued("position_id")
        index = rows.c.position_id - 1
        return rows, index, func.json_extract(array, func.concat("$[", index, "]"))
    rows = func.json_each(array).table_valued("key", "value")
    return rows, rows.c.key, rows.c.value


def _field(dialect: str, item: Any, key: str | None) -> Any:
    if dialect == "postgresql":
        return item[key].astext if key else item.op("#>>", return_type=String())(literal_column("'{}'"))
    if dialect in {"mysql", "mariadb"}:
        raw = func.json_extract(item, "$." + key) if key else item
        return func.json_unquote(raw, type_=String())
    return func.json_extract(item, "$." + key, type_=String()) if key else item


def _timestamp(dialect: str, value: Any) -> Any:
    if dialect == "postgresql":
        # Legacy timestamps without an offset are UTC even in a non-UTC DB session.
        zoned = value.regexp_match(r"(Z|[+-][0-9]{2}:?[0-9]{2})$")
        normalized = case((zoned, value), (value != "", value + literal("+00:00")))
        return cast(normalized, DateTime(timezone=True))
    if dialect in {"mysql", "mariadb"}:
        zone = case((func.substr(value, -6, 1).in_(["+", "-"]), func.right(value, 6)))
        local = func.replace(func.left(value, func.length(value) - case(
            (zone.is_not(None), 6), (func.right(value, 1) == "Z", 1), else_=0,
        )), "T", " ")
        return func.convert_tz(cast(local, mysql.DATETIME(fsp=6)),
                               func.coalesce(zone, "+00:00"), "+00:00", type_=DateTime())
    # SQLite's datetime() rounds subseconds. Preserve all six digits separately.
    zone = case((func.substr(value, -6, 1).in_(["+", "-"]), func.substr(value, -6)), else_="")
    whole = func.datetime(type_coerce(func.substr(value, 1, 19), String()) + zone)
    digits = case((func.substr(value, 20, 1) == ".", func.substr(
        value, 21, func.length(value) - 20 - func.length(zone),
    )), else_="")
    fraction = func.substr(func.rtrim(digits, "Z") + literal("000000"), 1, 6)
    return type_coerce(type_coerce(whole, String()) + "." + fraction, DateTime())


def history_source(dialect: str, source: str) -> Select[Any]:
    reports = source == "report"
    model = ScanReport if reports else VulnerabilityCase
    rows, index, item = _elements(dialect, model.audit_history)

    def field(name: str, default: str) -> Any:
        return func.coalesce(_field(dialect, item, name), default)

    if reports:
        target = func.coalesce(func.nullif(ScanReport.file_name, ""), ScanReport.scan_task_name)
    else:
        target = VulnerabilityCase.asset_name + " · " + VulnerabilityCase.cve_id
    stamp = _timestamp(dialect, _field(dialect, item, "occurred_at"))
    return select(
        (literal("report:" if reports else "vulnerability:") + model.id
         + ":" + cast(index, String())).label("id"),
        literal(source).label("source"),
        field("action" if reports else "status", "unknown").label("action"),
        field("operator", "system").label("operator"),
        field("detail" if reports else "reason", "").label("detail"),
        target.label("target"),
        stamp.label("occurred_at"),
    ).select_from(model).join(rows, true())


def scoped_task_ids(dialect: str, allowed: set[str], *, reports: bool) -> Select[Any]:
    """Only expose records whose task and every piece of evidence are in scope."""
    parts = []
    evidence = [
        (ScanTask.asset_ids, None), (ScanTask.asset_snapshot, "id"), (ScanTask.findings, "asset_id"),
    ]
    if reports:
        evidence.extend([(ScanReport.asset_snapshot, "id"), (ScanReport.finding_snapshot, "asset_id")])
    for array, field in evidence:
        rows, _, item = _elements(dialect, array)
        key = ScanReport.id if reports else ScanTask.id
        asset = _field(dialect, item, field)
        query = select(key.label("record_id"), asset.label("asset_id")).select_from(array.class_)
        if reports and array.class_ is ScanTask:
            query = query.join(ScanReport, ScanReport.scan_task_id == ScanTask.id)
        parts.append(query.join(rows, true()))
    if reports:
        parts.append(select(ScanReport.id, VulnerabilityFinding.asset_id).join(
            VulnerabilityFinding, VulnerabilityFinding.scan_task_id == ScanReport.scan_task_id,
        ))
    ids = union_all(*parts).subquery()
    return select(ids.c.record_id).where(
        ids.c.asset_id.is_not(None), ids.c.asset_id != "",
    ).group_by(ids.c.record_id).having(
        func.count() == func.count(case((ids.c.asset_id.in_(allowed), 1))),
    )
