from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal, require_admin
from src.database import get_session
from src.schemas.dashboard import (
    DashboardHistoryResponse, DashboardOperationsResponse, DashboardResponse,
    DashboardServicesResponse,
)
from src.services import dashboard as service
from src.services.asset_access import visible_asset_ids
from src.services.dashboard_access import DashboardSection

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
