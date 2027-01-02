from collections.abc import Generator
import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal, require_system_admin
from src.database import get_session
from src.services import patch_fleet_worker as worker, patch_fleets as fleets

router = APIRouter(prefix="/fleets")
log = logging.getLogger(__name__)


def operator(response: Response, principal: AuthPrincipal = Depends(require_system_admin)) -> AuthPrincipal:
    response.headers["Cache-Control"] = "private, no-store"
    if not principal.user_id or principal.auth_type != "session" or principal.must_change_password:
        raise HTTPException(403, "多机补丁需要管理员登录会话")
    return principal


def database(session: Session = Depends(get_session)) -> Generator[Session, None, None]:
    try:
        yield session
    except IntegrityError as exc:
        session.rollback()
        log.warning("Patch fleet persistence conflict")
        raise HTTPException(409, fleets.STALE) from exc
    except (SQLAlchemyError, ValueError) as exc:
        session.rollback()
        log.error("Patch fleet unavailable (%s)", type(exc).__name__)
        raise HTTPException(503, "多机计划读取失败，请刷新核对批次") from exc


Actor = Annotated[AuthPrincipal, Depends(operator)]
Database = Annotated[Session, Depends(database)]


@router.get("")
def history(
    db: Database, actor: Actor, offset: int = Query(0, ge=0, le=2147483647), limit: int = Query(10, ge=1, le=30),
) -> dict[str, object]:
    return fleets.history(db, actor, offset, limit)


@router.get("/{uid}")
def detail(uid: UUID, db: Database, actor: Actor) -> dict[str, object]:
    return fleets.fetch(db, str(uid)).view(actor)


@router.post("", status_code=201)
def create(form: fleets.Selection, db: Database, actor: Actor) -> dict[str, object]:
    return fleets.create(db, actor, form).view(actor)


@router.post("/{uid}/commands", status_code=202)
def command(
    uid: UUID, form: fleets.Command, request: Request, tasks: BackgroundTasks, db: Database, actor: Actor,
) -> dict[str, object]:
    session_id, _, revision = request.state.read_scope
    runtime = request.app.state
    authority = worker.Authority(actor, session_id, revision, runtime.runtime_settings, runtime.credential_vault)
    authority.verify(db)
    fleet = fleets.claim(db, actor, str(uid), form)
    if fleet.state in fleets.ACTIVE:
        tasks.add_task(worker.work, runtime.session_factory, authority, fleet.id, fleet.version, form.reason)
    return fleet.view(actor)
