"""Projected event summaries only. Raw snapshots and user agents stay in the database."""
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func, literal, select, union_all
from sqlalchemy.orm import Session
from sqlalchemy.sql.selectable import Subquery

from src.auth import AuthPrincipal, require_admin
from src.database import get_session
from src.models.asset_access import UserAccessAudit
from src.models.auth import LoginAudit
from src.models.cmdb import CmdbChangeAudit

router = APIRouter(prefix="/audit-log", tags=["audit-log"])


def _entries(login_success: bool | None) -> Subquery:
    login, account, change = LoginAudit, UserAccessAudit, CmdbChangeAudit
    logins = select(
        login.id.label("id"), literal("login").label("source"),
        case((login.success.is_(True), "login_success"), else_="login_failed").label("action"),
        login.username.label("operator"), login.reason.label("detail"),
        login.username.label("target"), login.occurred_at.label("occurred_at"),
    )
    if login_success is not None:
        return logins.where(login.success.is_(login_success)).subquery()
    return union_all(
        logins,
        select(account.id, literal("user_access"), account.action, account.operator_username,
               account.reason, account.username, account.occurred_at),
        select(change.id, literal("cmdb"), change.action, change.operator_username,
               change.entity_type, change.entity_id, change.occurred_at),
    ).subquery()


@router.get("")
def list_events(
    source: Literal["login", "user_access", "cmdb"] | None = None,
    operator: str | None = Query(None, max_length=100), action: str | None = Query(None, max_length=64),
    since: datetime | None = None, until: datetime | None = None, login_success: bool | None = None,
    page: int = Query(1, ge=1, le=100000000), page_size: int = Query(20, ge=1, le=100),
    _actor: AuthPrincipal = Depends(require_admin), db: Session = Depends(get_session),
) -> dict[str, object]:
    events = _entries(login_success)
    cols = events.c
    query = select(events)
    if source:
        query = query.where(cols.source == source)
    if operator:
        query = query.where(cols.operator.icontains(operator.strip(), autoescape=True))
    if action:
        query = query.where(cols.action == action)
    if since:
        query = query.where(cols.occurred_at >= since)
    if until:
        query = query.where(cols.occurred_at <= until)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    page_query = query.order_by(cols.occurred_at.desc(), cols.id.desc()).limit(page_size).offset((page - 1) * page_size)
    return {"total": total, "items": [dict(row) for row in db.execute(page_query).mappings()]}
