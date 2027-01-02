"""Recover pending receipts on restart without dispatching a second copy."""
import asyncio
import logging
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from src.auth import AuthPrincipal
from src.models.auth import User
from src.models.platform_setting import PlatformSetting as Row
from src.schemas.automation_workflows import Command
from src.schemas.execution_nodes import Job
from src.services import automation_workflows as flows, execution_nodes as nodes
from src.services.workflow_nodes import Receipt, WAIT, WorkflowConflict

log = logging.getLogger(__name__)


def process(db: Session, row: Row, healthy: bool) -> None:
    ticket = Receipt.model_validate_json(row.value)
    if row.key != WAIT + str(ticket.uid):
        raise ValueError("节点等待记录不一致")
    pending = db.get(Row, nodes.LIVE + str(ticket.uid))
    if pending and Job.model_validate_json(pending.value).created_at + timedelta(hours=1) > nodes.now():
        return
    owner = db.get(User, ticket.owner)
    if (not owner or owner.username != row.updated_by or owner.access_revision != ticket.revision
            or not owner.enabled or owner.role != "admin" or owner.must_change_password):
        return
    actor = AuthPrincipal(owner.username, owner.role, owner.id, "session")
    item = flows.read(db, ticket.plan, actor)
    run = item.run
    if (not run or run.number != ticket.number or run.status != "waiting"
            or run.states.get(ticket.step) != "ready" or run.jobs.get(ticket.step) != ticket.uid
            or not any(s.id == ticket.step and s.task and s.task.auto_collect for s in item.steps)):
        return
    command = Command(action="collect", version=item.version, step_id=ticket.step)
    flows.execute(db, ticket.plan, command, actor, healthy)


def tick(factory: sessionmaker[Session], healthy: bool, cursor: str = "") -> str:
    with factory() as db:
        keys = list(db.scalars(select(Row.key).where(Row.key.startswith(WAIT), Row.key > cursor)
                               .order_by(Row.key).limit(32)))
    for key in keys:
        try:
            with factory() as db:
                row = db.get(Row, key)
                if row:
                    process(db, row, healthy)
        except (HTTPException, WorkflowConflict, flows.MissingWorkflow) as exc:
            log.info("Automatic receipt deferred: %s (%s)", key, type(exc).__name__)
        except (ValueError, SQLAlchemyError) as exc:
            log.error("Automatic receipt unavailable: %s (%s)", key, type(exc).__name__)
    return keys[-1] if len(keys) == 32 else ""


async def run(factory: sessionmaker[Session], tasks: dict[str, asyncio.Task], stop: asyncio.Event) -> None:
    cursor = ""
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=3)
            return
        except TimeoutError:
            if stop.is_set():
                return
        try:
            healthy = all(name in tasks and not tasks[name].done() for name in ("monitoring", "knowledge"))
            cursor = await asyncio.to_thread(tick, factory, healthy, cursor)
        except Exception as exc:
            log.error("Automatic workflow check failed (%s)", type(exc).__name__)
