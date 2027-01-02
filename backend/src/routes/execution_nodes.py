"""Keep administrator sessions separate from machine credentials."""
from collections.abc import Awaitable, Callable
import logging
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal, require_system_admin
from src.database import get_session
from src.schemas.execution_nodes import AgentPoll, Complete, Dispatch, Lease, Register
from src.services import execution_nodes as service
from src.services import control_queue


class PrivateRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handle = super().get_route_handler()

        async def invoke(request: Request) -> Response:
            try:
                response = await handle(request)
            except RequestValidationError as exc:
                raise HTTPException(422, "请检查执行节点、任务和结果参数") from exc
            except (SQLAlchemyError, ValueError) as exc:
                logging.getLogger(__name__).error("Execution store failed: %s", type(exc).__name__)
                raise HTTPException(503, "执行记录暂时不可用") from exc
            response.headers["Cache-Control"] = "private, no-store"
            return response
        return invoke


router = APIRouter(prefix="/execution", tags=["operations"], route_class=PrivateRoute)


def admin(actor: AuthPrincipal = Depends(require_system_admin)) -> AuthPrincipal:
    if not actor.user_id or actor.auth_type != "session" or actor.must_change_password:
        raise HTTPException(403, "执行节点管理需要管理员登录会话")
    return actor


def machine(request: Request) -> str:
    values = request.headers.getlist("Authorization")
    if len(values) != 1 or not values[0].startswith("Bearer "):
        raise HTTPException(401, "需要节点凭据")
    return values[0][7:]


@router.get("", dependencies=[Depends(admin)])
def list_nodes(
    offset: int = Query(0, ge=0, le=2_147_483_647), limit: int = Query(20, ge=1, le=50),
    db: Session = Depends(get_session),
) -> dict:
    return service.overview(db, offset, limit)


@router.post("/nodes", status_code=201)
def create_node(form: Register, db: Session = Depends(get_session), actor: AuthPrincipal = Depends(admin)) -> dict:
    return service.manage(db, actor, "register", uuid4(), form)


@router.post("/nodes/{uid}/{action}")
def manage_node(
    uid: UUID, action: Literal["rotate", "disable"],
    db: Session = Depends(get_session), actor: AuthPrincipal = Depends(admin),
) -> dict:
    return service.manage(db, actor, action, uid)


@router.post("/jobs", status_code=201)
def submit_job(form: Dispatch, db: Session = Depends(get_session), actor: AuthPrincipal = Depends(admin)) -> dict:
    return service.dispatch(db, actor, form)


@router.post("/jobs/{uid}/cancel")
def cancel_job(uid: UUID, db: Session = Depends(get_session), actor: AuthPrincipal = Depends(admin)) -> dict:
    return service.cancel(db, actor, uid)


@router.post("/agent/poll")
def poll(form: AgentPoll, db: Session = Depends(get_session), token: str = Depends(machine)) -> dict | None:
    return service.handle(db, token, form)


@router.post("/agent/renew")
def renew(form: Lease, db: Session = Depends(get_session), token: str = Depends(machine)) -> dict | None:
    return service.handle(db, token, form)


@router.post("/agent/complete")
def complete(form: Complete, db: Session = Depends(get_session), token: str = Depends(machine)) -> dict | None:
    return service.handle(db, token, form)


@router.get("/control", dependencies=[Depends(admin)])
def controls(db: Session = Depends(get_session)) -> dict:
    return control_queue.history(db)


@router.post("/control/reviews", status_code=202)
def review(form: control_queue.Review, request: Request, db: Session = Depends(get_session),
           actor: AuthPrincipal = Depends(admin)) -> dict:
    session_id, _, revision = request.state.read_scope
    return control_queue.review(db, actor, form, session_id, revision)
