from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal, require_admin
from src.database import get_session
from src.schemas.dashboard import (
    DashboardAttentionListResponse, DashboardHistoryResponse, DashboardOperationsResponse,
    DashboardResponse, DashboardServicesResponse,
)
from src.services import dashboard as service, dashboard_attention
from src.services.asset_access import visible_asset_ids
from src.services.dashboard_access import AttentionKind, DashboardSection, resolve_attention_scope

router = APIRouter(prefix="/dashboard", tags=["dashboard"])
DashboardRead = (
    DashboardResponse | DashboardOperationsResponse | DashboardServicesResponse | DashboardHistoryResponse
)
RESPONSE_MODELS = {
    None: DashboardResponse,
    "operations": DashboardOperationsResponse,
    "services": DashboardServicesResponse,
    "history": DashboardHistoryResponse,
}


@router.get("")
def read_dashboard(
    request: Request,
    section: DashboardSection | None = None,
    principal: AuthPrincipal = Depends(require_admin),
    session: Session = Depends(get_session),
) -> DashboardRead:
    return RESPONSE_MODELS[section].model_validate(service.get_snapshot(
        session, visible_asset_ids(session, principal),
        request.app.state.platform_runtime["connection"]["collection_interval_seconds"],
        section=section,
    ))


@router.get("/attention")
def read_attention(
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    kind: AttentionKind | None = None,
    principal: AuthPrincipal = Depends(require_admin),
    session: Session = Depends(get_session),
) -> DashboardAttentionListResponse:
    scope = resolve_attention_scope(session, visible_asset_ids(session, principal), kind)
    items, counts = dashboard_attention.get_page(
        session, scope, offset, limit, kind,
        monitoring_interval_seconds=request.app.state.platform_runtime["connection"]["collection_interval_seconds"],
    )
    return DashboardAttentionListResponse.model_validate({"items": items, "total": counts["total"]})
