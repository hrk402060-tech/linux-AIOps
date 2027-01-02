from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.models.cmdb import CmdbChangeAudit
from src.models.platform_setting import PlatformSetting
from src.schemas.automation_workflows import Command, Definition, Run, Workflow, guarded
from src.services import settings_repository, workflow_assets
from src.services.automation_engine import WorkflowConflict, transition

PREFIX = "automation.plan."
BRANCH_PREFIX = "automation.branch."
NODE_PREFIX = "automation.distributed."
AUTO_PREFIX = "automation.automatic."


def _plan_key(item: Definition) -> str:
    if any(s.task and s.task.auto_collect for s in item.steps):
        return f"{AUTO_PREFIX}{item.id}"
    if any(step.task for step in item.steps):
        return f"{NODE_PREFIX}{item.id}"
    return f"{BRANCH_PREFIX if guarded(item.steps) else PREFIX}{item.id}"


def _history_key(item: Workflow, number: int) -> str:
    return f"automation.{'branch-run' if guarded(item.steps) else 'run'}.{item.id}.{number}"


def _row(db: Session, identifier: UUID, lock: bool = False) -> PlatformSetting | None:
    query = select(PlatformSetting).where(PlatformSetting.key.in_([
        f"{PREFIX}{identifier}", f"{BRANCH_PREFIX}{identifier}", f"{NODE_PREFIX}{identifier}", f"{AUTO_PREFIX}{identifier}",
    ]))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalars(query).one_or_none()


def _authorize(db: Session, item: Definition, actor: AuthPrincipal, *, check_assets: bool = False) -> None:
    for step in item.steps:
        if step.kind == "asset_group":
            workflow_assets.authorize(db, actor, step)
            if check_assets:
                workflow_assets.assets(db, step, lock=False)


class MissingWorkflow(Exception):
    """A workflow or historical run does not exist."""


def decode(row: PlatformSetting) -> Workflow:
    item = Workflow.model_validate_json(row.value)
    if row.key != _plan_key(item):
        raise ValueError("流程编号与存储不一致")
    return item


def listing(db: Session, limit: int, offset: int) -> dict[str, object]:
    scope = or_(*(PlatformSetting.key.startswith(key) for key in (PREFIX, BRANCH_PREFIX, NODE_PREFIX, AUTO_PREFIX)))
    rows = db.scalars(select(PlatformSetting).where(scope).order_by(
        PlatformSetting.updated_at.desc(), PlatformSetting.key.desc(),
    ).offset(offset).limit(limit))
    items = [{"id": item.id, "name": item.name, "status": item.run.status if item.run else "draft"}
             for item in map(decode, rows)]
    total = db.scalar(select(func.count()).select_from(PlatformSetting).where(scope))
    return {"items": items, "total": total}


def read(db: Session, identifier: UUID, actor: AuthPrincipal) -> Workflow:
    row = _row(db, identifier)
    if row is None:
        raise MissingWorkflow
    item = decode(row)
    _authorize(db, item, actor)
    return item


def historical(db: Session, identifier: UUID, number: int, actor: AuthPrincipal) -> Run:
    item = read(db, identifier, actor)
    if not item.run or number > item.run.number:
        raise MissingWorkflow
    if number == item.run.number:
        return item.run
    row = db.get(PlatformSetting, _history_key(item, number))
    if row is None:
        raise MissingWorkflow
    run = Run.model_validate_json(row.value)
    if run.number != number:
        raise ValueError("历史记录与运行编号不一致")
    return run


def persist(db: Session, row: PlatformSetting, item: Workflow, actor: AuthPrincipal,
            command: Command | None = None) -> Workflow:
    row.value = item.model_dump_json(exclude_defaults=True)
    row.updated_by, row.updated_at = actor.username, datetime.now(timezone.utc)
    db.add(row)
    db.add(CmdbChangeAudit(
        id=str(uuid4()), entity_type="automation_workflow", entity_id=str(item.id),
        action=command.action if command else "created", operator_user_id=actor.user_id,
        operator_username=actor.username, trace_id=str(item.id), before_snapshot=None,
        after_snapshot={"version": item.version, "step_id": command.step_id if command else None,
                        "run": item.run.number if item.run else None,
                        "status": item.run.status if item.run else "draft",
                        "batch": item.run.batch.status if item.run and item.run.batch else None},
    ))
    settings_repository.commit(db)
    return item


def create(db: Session, definition: Definition, actor: AuthPrincipal) -> Workflow:
    settings_repository.lock(db)
    key = _plan_key(definition)
    row = _row(db, definition.id, lock=True)
    if row:
        existing = decode(row)
        _authorize(db, existing, actor)
        if existing.name != definition.name or existing.steps != definition.steps:
            raise WorkflowConflict("流程编号已使用，请重新新建流程")
        db.rollback()
        return existing
    _authorize(db, definition, actor)
    for step in definition.steps:
        if step.kind == "asset_group":
            workflow_assets.register(db, step)
    item = Workflow(**definition.model_dump())
    return persist(db, PlatformSetting(key=key), item, actor)


def execute(db: Session, identifier: UUID, command: Command, actor: AuthPrincipal, healthy: bool) -> Workflow:
    settings_repository.lock(db)
    row = _row(db, identifier, lock=True)
    if row is None:
        raise MissingWorkflow
    item = decode(row)
    _authorize(db, item, actor, check_assets=command.action == "start")
    if item.version != command.version:
        raise WorkflowConflict("流程已更新，请刷新后核对当前进度")
    if command.action == "start" and item.run:
        db.add(PlatformSetting(key=_history_key(item, item.run.number),
                               value=item.run.model_dump_json(exclude_defaults=True), updated_by=actor.username))
    item.run = transition(db, item, command, actor, healthy)
    item.version += 1
    Workflow.model_validate(item.model_dump())
    return persist(db, row, item, actor, command)
