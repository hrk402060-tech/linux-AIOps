from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal, require_system_admin
from src.database import get_session
from src.schemas.platform_data import DataCleanupPreview, DataJobCreate, DataJobResponse, HistoryScope
from src.services import platform_data

router = APIRouter(prefix="/system/data-jobs", tags=["platform-data"],
                   dependencies=[Depends(require_system_admin)])


@router.get("/preview", response_model=DataCleanupPreview, response_model_exclude_none=True)
def preview_cleanup(
    request: Request, response: Response,
    scope: HistoryScope | None = None,
    retention_days: int | None = Query(None, ge=30, le=3650),
    principal: AuthPrincipal = Depends(require_system_admin), session: Session = Depends(get_session),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    if scope is None and retention_days is not None:
        raise HTTPException(status_code=422, detail="请选择要清理的作业历史类型")
    try:
        return platform_data.preview(session, request.app.state.runtime_settings,
                                     principal.username, principal.user_id, scope, retention_days)
    except (ValueError, SQLAlchemyError) as error:
        raise HTTPException(status_code=503, detail="无法读取清理范围，请稍后重试") from error


@router.get("")
def list_data_jobs(
    category: Literal["cleanup", "backup"] | None = None,
    limit: int | None = Query(None, ge=1, le=100), offset: int | None = Query(None, ge=0, le=2_147_483_647),
    session: Session = Depends(get_session),
) -> dict[str, object]:
    try:
        return platform_data.list_jobs(session, category, limit, offset)
    except SQLAlchemyError as error:
        raise HTTPException(status_code=503, detail="无法读取数据任务，请稍后重试") from error


@router.post("", response_model=DataJobResponse, status_code=202)
def create_data_job(
    payload: DataJobCreate, request: Request,
    principal: AuthPrincipal = Depends(require_system_admin),
    session: Session = Depends(get_session),
) -> dict[str, object]:
    if payload.kind == "cleanup" and payload.preview is None:
        raise HTTPException(status_code=409, detail="缺少有效预览，请刷新页面并重新统计清理范围")
    try:
        item = platform_data.enqueue(
            session, request.app.state.runtime_settings, payload,
            principal.username, principal.user_id,
        )
        return platform_data.serialize(item)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except (SQLAlchemyError, OSError) as error:
        raise HTTPException(status_code=503, detail="数据任务无法创建，请检查存储配置") from error
