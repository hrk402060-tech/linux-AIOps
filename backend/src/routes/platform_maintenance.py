"""Admin recovery requests only; all maintenance operations run on the host."""
from collections.abc import Awaitable, Callable
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal, require_system_admin
from src.database import get_session
from src.services import platform_maintenance as service

logger = logging.getLogger(__name__)


class RecoveryRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        execute = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                result = await execute(request)
            except RequestValidationError as exc:
                raise HTTPException(422, "申请参数或确认内容无效", headers={"Cache-Control": "no-store"}) from exc
            except HTTPException as exc:
                exc.headers = {**(exc.headers or {}), "Cache-Control": "no-store"}
                raise
            result.headers["Cache-Control"] = "no-store"
            return result

        return handle


router = APIRouter(prefix="/platform-maintenance", tags=["platform-maintenance"], route_class=RecoveryRoute)


def handle(session: Session, actor: AuthPrincipal, payload: service.Submission | None = None) -> dict:
    try:
        return service.recovery(session, actor, payload)
    except service.Unconfigured as exc:
        raise HTTPException(404, "本站未配置维护入口") from exc
    except service.Conflict as exc:
        raise HTTPException(409, "维护状态已变化或有待处理申请，请刷新并联系运维核对") from exc
    except (SQLAlchemyError, OSError, ValueError, OverflowError, RecursionError) as exc:
        logger.error("Recovery view or request unavailable: %s", type(exc).__name__)
        raise HTTPException(503, "暂时无法核对恢复状态，请联系运维") from exc


@router.get("/recovery")
def read_recovery(
    actor: AuthPrincipal = Depends(require_system_admin), session: Session = Depends(get_session),
) -> dict:
    return handle(session, actor)


@router.post("/recovery", status_code=202)
def request_recovery(
    payload: service.Submission, actor: AuthPrincipal = Depends(require_system_admin),
    session: Session = Depends(get_session),
) -> dict:
    if actor.auth_type != "session" or not actor.user_id:
        raise HTTPException(403, "请使用管理员账号登录后提交维护申请")
    return handle(session, actor, payload)
