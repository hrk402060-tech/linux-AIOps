"""Single-claim tickets for privileged platform workers, independent from pull agents."""
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.models.cmdb import CmdbChangeAudit
from src.models.platform_setting import PlatformSetting as Row
from src.models.scan_task import ScanStatus
from src.schemas.execution_nodes import Alias, Strict
from src.services import asset_access, scan_tasks, settings_repository

BEAT = "control.worker."
WAIT = "control.wait."
BUSY = "control.busy."
DONE = "control.done."


class Review(Strict):
    id: UUID
    task_id: str = Field(min_length=1, max_length=36)
    pool: Alias


class Worker(Strict):
    pool: Alias
    name: Alias
    at: datetime


class Ticket(Strict):
    id: UUID
    pool: Alias
    owner: str
    owner_id: str
    session_id: str
    access_revision: int
    kind: Literal["review", "preview", "execute", "rollback"]
    reference: str
    version: str
    reason: str = ""
    state: Literal["queued", "claimed", "done", "blocked", "unknown"] = "queued"
    worker: Alias | None = None
    created_at: datetime
    message: str = ""

    def public(self) -> dict:
        return self.model_dump(mode="json", exclude={"session_id", "owner_id", "access_revision", "reason"})


def now() -> datetime:
    return datetime.now(timezone.utc)


def heartbeat(db: Session, pool: str, name: str) -> None:
    runner = Worker(pool=pool, name=name, at=now())
    key = BEAT + pool + "." + name
    row = db.get(Row, key) or Row(key=key)
    row.value, row.updated_by = runner.model_dump_json(), "control"
    db.add(row)
    settings_repository.commit(db)


def online(db: Session) -> list[Worker]:
    active = db.scalars(select(Row).where(Row.key.startswith(BEAT), Row.updated_at > now() - timedelta(seconds=45)))
    return [Worker.model_validate_json(r.value) for r in active]


def history(db: Session) -> dict:
    jobs = []
    for prefix in (BUSY, WAIT, DONE):
        rows = db.scalars(select(Row).where(Row.key.startswith(prefix)).order_by(Row.updated_at.desc()).limit(50))
        jobs.extend(Ticket.model_validate_json(r.value).public() for r in rows)
    return {"workers": online(db), "jobs": jobs}


def audit(db: Session, entry: Ticket) -> None:
    db.add(CmdbChangeAudit(entity_type="control_task", entity_id=str(entry.id), trace_id=str(entry.id),
                           action=entry.state, operator_user_id=entry.owner_id, operator_username=entry.owner,
                           after_snapshot=entry.public()))


def enqueue(db: Session, ticket: Ticket) -> None:
    if not any(worker.pool == ticket.pool for worker in online(db)):
        raise HTTPException(409, "所选节点池当前没有在线的受信工作进程")
    if db.scalar(select(func.count()).select_from(Row).where(Row.key.startswith(WAIT))) >= 128:
        raise HTTPException(409, "控制任务队列已满")
    if any(db.get(Row, prefix + str(ticket.id)) for prefix in (WAIT, BUSY, DONE)):
        raise HTTPException(409, "任务已派发，请查阅原记录")
    db.add(Row(key=WAIT + str(ticket.id), value=ticket.model_dump_json(), updated_by=ticket.owner))
    audit(db, ticket)


def review(db: Session, actor: AuthPrincipal, form: Review, session: str, revision: int) -> dict:
    settings_repository.lock(db)
    task = scan_tasks.get_task(db, form.task_id)
    if not task or not task.read_only or task.archived or task.status not in (ScanStatus.QUEUED, ScanStatus.COMPLETED):
        raise HTTPException(409, "请选择排队中或已完成的只读任务")
    asset_access.require_assets(db, actor, task.asset_ids)
    ticket = Ticket(id=form.id, pool=form.pool, owner_id=str(actor.user_id), owner=actor.username,
                    session_id=session, access_revision=revision, reference=task.id, version=task.updated_at.isoformat(),
                    kind="review", created_at=now())
    enqueue(db, ticket)
    settings_repository.commit(db)
    return ticket.public()


def wave(db: Session, actor: AuthPrincipal, pool: str, session: str, revision: int, uid: str,
         version: int, action: str, reason: str) -> None:
    ticket = Ticket(id=uuid4(), pool=pool, owner_id=str(actor.user_id), owner=actor.username, session_id=session,
                    access_revision=revision, reference=uid, version=str(version), reason=reason, kind=action,
                    created_at=now())
    enqueue(db, ticket)


def claim(db: Session, pool: str, worker: str) -> Ticket | None:
    if db.scalar(select(Row.key).where(Row.key.startswith(WAIT)).limit(1)) is None:
        return None
    settings_repository.lock(db)
    entries = db.scalars(select(Row).where(Row.key.startswith(WAIT)).order_by(Row.updated_at, Row.key))
    for row in entries:
        ticket = Ticket.model_validate_json(row.value)
        if ticket.pool != pool:
            continue
        if row.key != WAIT + str(ticket.id):
            raise ValueError("派发记录与任务不匹配")
        ticket.state, ticket.worker = "claimed", worker
        row.key, row.value, row.updated_at = BUSY + str(ticket.id), ticket.model_dump_json(), now()
        audit(db, ticket)
        settings_repository.commit(db)
        return ticket
    db.rollback()
    return None


def finish(db: Session, ticket: Ticket) -> None:
    row = settings_repository.record(db, BUSY + str(ticket.id))
    if not row or Ticket.model_validate_json(row.value).worker != ticket.worker:
        raise ValueError("任务领取记录不匹配")
    ticket.session_id, ticket.reason = "", ""
    row.key, row.value, row.updated_at = DONE + str(ticket.id), ticket.model_dump_json(), now()
    audit(db, ticket)
    settings_repository.commit(db)
