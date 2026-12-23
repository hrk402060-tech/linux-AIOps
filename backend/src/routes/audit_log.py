from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal, require_admin
from src.database import get_session
from src.services import asset_access
from src.services.audit_log import AuditFilters, list_entries

router = APIRouter(prefix="/audit-log", tags=["audit-log"])


@router.get("")
def read_audit_log(
    source: str | None = None, operator: str | None = None, action: str | None = None,
    client_ip: str | None = Query(default=None, min_length=1, max_length=64),
    failure_reason: str | None = Query(default=None, min_length=1, max_length=64),
    login_success: bool | None = None,
    since: datetime | None = None, until: datetime | None = None,
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
    principal: AuthPrincipal = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict[str, object]:
    filters = AuditFilters(source, operator, action, client_ip, failure_reason, login_success, since, until)
    return list_entries(
        session, filters, page, page_size,
        visible_asset_ids=asset_access.visible_asset_ids(session, principal),
        include_kubernetes=principal.role == "admin" and principal.auth_type == "session",
    )
