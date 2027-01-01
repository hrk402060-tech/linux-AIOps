from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.models.cmdb import CmdbChangeAudit
from src.models.platform_setting import PlatformSetting
from src.schemas.automation_workflows import Command, Definition, Run, Workflow
from src.services import settings_repository
from src.services.automation_engine import WorkflowConflict, transition

PREFIX = "automation.plan."


class MissingWorkflow(Exception):
    """A workflow or historical run does not exist."""


def decode(row: PlatformSetting) -> Workflow:
    item = Workflow.model_validate_json(row.value)
    if row.key != f"{PREFIX}{item.id}":
        raise ValueError("流程编号与存储不一致")
    return item


def listing(db: Session, limit: int, offset: int) -> dict[str, object]:
    scope = PlatformSetting.key.startswith(PREFIX)
    rows = db.scalars(select(PlatformSetting).where(scope).order_by(
        PlatformSetting.updated_at.desc(), PlatformSetting.key.desc(),
    ).offset(offset).limit(limit))
    items = [{"id": item.id, "name": item.name, "status": item.run.status if item.run else "draft"}
             for item in map(decode, rows)]
    total = db.scalar(select(func.count()).select_from(PlatformSetting).where(scope))
    return {"items": items, "total": total}


def read(db: Session, identifier: UUID) -> Workflow:
    row = db.get(PlatformSetting, f"{PREFIX}{identifier}")
    if row is None:
        raise MissingWorkflow
    return decode(row)


def historical(db: Session, identifier: UUID, number: int) -> Run:
    item = read(db, identifier)
    if not item.run or number > item.run.number:
        raise MissingWorkflow
    if number == item.run.number:
        return item.run
    row = db.get(PlatformSetting, f"automation.run.{identifier}.{number}")
    if row is None:
        raise MissingWorkflow
    run = Run.model_validate_json(row.value)
    if run.number != number:
        raise ValueError("历史记录与运行编号不一致")
    return run


def persist(db: Session, row: PlatformSetting, item: Workflow, actor: AuthPrincipal,
            command: Command | None = None) -> Workflow:
    row.value, row.updated_by, row.updated_at = item.model_dump_json(), actor.username, datetime.now(timezone.utc)
    db.add(row)
    db.add(CmdbChangeAudit(
        id=str(uuid4()), entity_type="automation_workflow", entity_id=str(item.id),
        action=command.action if command else "created", operator_user_id=actor.user_id,
        operator_username=actor.username, trace_id=str(uuid4()), before_snapshot=None,
        after_snapshot={"version": item.version, "step_id": command.step_id if command else None,
                        "run": item.run.number if item.run else None,
                        "status": item.run.status if item.run else "draft"},
    ))
    settings_repository.commit(db)
    return item


def create(db: Session, definition: Definition, actor: AuthPrincipal) -> Workflow:
    settings_repository.lock(db)
    key = f"{PREFIX}{definition.id}"
    row = settings_repository.record(db, key)
    if row:
        existing = decode(row)
        if existing.name != definition.name or existing.steps != definition.steps:
            raise WorkflowConflict("流程编号已使用，请重新新建流程")
        db.rollback()
        return existing
    item = Workflow(**definition.model_dump())
    return persist(db, PlatformSetting(key=key), item, actor)


def execute(db: Session, identifier: UUID, command: Command, actor: AuthPrincipal, healthy: bool) -> Workflow:
    settings_repository.lock(db)
    row = settings_repository.record(db, f"{PREFIX}{identifier}")
    if row is None:
        raise MissingWorkflow
    item = decode(row)
    if item.version != command.version:
        raise WorkflowConflict("流程已更新，请刷新后核对当前进度")
    if command.action == "start" and item.run:
        db.add(PlatformSetting(key=f"automation.run.{item.id}.{item.run.number}",
                               value=item.run.model_dump_json(), updated_by=actor.username))
    item.run = transition(db, item, command, actor.username, healthy)
    item.version += 1
    return persist(db, row, item, actor, command)
