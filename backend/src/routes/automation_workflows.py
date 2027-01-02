from collections.abc import Awaitable, Callable
import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal, require_system_admin
from src.database import get_session
from src.schemas.automation_workflows import Command, Definition, Run, Target, Workflow
from src.services import workflow_assets
from src.services import automation_workflows as service
from src.services.automation_engine import WorkflowConflict

logger = logging.getLogger(__name__)


class WorkflowRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        execute = super().get_route_handler()
        headers = {"Cache-Control": "no-store"}

        async def handle(request: Request) -> Response:
            try:
                response = await execute(request)
            except RequestValidationError as error:
                raise HTTPException(422, "请检查流程名称、步骤类型及依赖关系", headers=headers) from error
            except WorkflowConflict as error:
                raise HTTPException(409, str(error), headers=headers) from error
            except service.MissingWorkflow as error:
                raise HTTPException(404, "流程或运行记录不存在", headers=headers) from error
            except (ValueError, SQLAlchemyError) as error:
                logger.error("Workflow storage unavailable: %s", type(error).__name__)
                raise HTTPException(503, "流程记录暂时不可用，请稍后重试", headers=headers) from error
            response.headers.update(headers)
            return response

        return handle


router = APIRouter(prefix="/automation-workflows", tags=["operations"], route_class=WorkflowRoute,
                   dependencies=[Depends(require_system_admin)])


@router.get("")
def list_workflows(
    limit: int = Query(10, ge=1, le=50), offset: int = Query(0, ge=0, le=2_147_483_647),
    db: Session = Depends(get_session),
) -> dict[str, object]:
    return service.listing(db, limit, offset)


@router.post("", status_code=201)
def create_workflow(
    payload: Definition, db: Session = Depends(get_session), actor: AuthPrincipal = Depends(require_system_admin),
) -> Workflow:
    return service.create(db, payload, actor)


@router.get("/{identifier}")
def read_workflow(
    identifier: UUID, db: Session = Depends(get_session), actor: AuthPrincipal = Depends(require_system_admin),
) -> Workflow:
    return service.read(db, identifier, actor)


@router.get("/{identifier}/targets")
def preview_targets(
    identifier: UUID, db: Session = Depends(get_session), actor: AuthPrincipal = Depends(require_system_admin),
) -> list[Target]:
    return workflow_assets.preview(db, service.read(db, identifier, actor))


@router.get("/{identifier}/runs/{number}")
def read_run(
    identifier: UUID, number: int = Path(ge=1, le=2_147_483_647), db: Session = Depends(get_session),
    actor: AuthPrincipal = Depends(require_system_admin),
) -> Run:
    return service.historical(db, identifier, number, actor)


@router.post("/{identifier}/commands")
def apply_command(
    request: Request, identifier: UUID, payload: Command,
    db: Session = Depends(get_session), actor: AuthPrincipal = Depends(require_system_admin),
) -> Workflow:
    tasks = request.app.state.scheduler_tasks
    healthy = all(name in tasks and not tasks[name].done() for name in ("monitoring", "knowledge"))
    return service.execute(db, identifier, payload, actor, healthy)
