"""The active queue is bounded. Claims and lifecycle changes share a transaction lock."""
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.models.auth import User
from src.models.cmdb import CmdbChangeAudit
from src.models.platform_setting import PlatformSetting as Row
from src.schemas.execution_nodes import (
    AgentPoll, ArchiveResult, BatchResult, BusinessResult, Complete, Dispatch, HostResult, Job, Lease, Node,
    Register, ServiceResult,
)
from src.services import settings_repository

NODE, LIVE, DONE = "execution.node.", "execution.pending.", "execution.finished."
TTL = timedelta(seconds=60)
LIMIT = 3


def now() -> datetime:
    return datetime.now(timezone.utc)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def lock(db: Session) -> None:
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(188, 1)"))
    else:
        settings_repository.lock(db)
    db.expire_all()


def audit(db: Session, uid: UUID, action: str, who: AuthPrincipal | Node, **info: object) -> None:
    agent = isinstance(who, Node)
    db.add(CmdbChangeAudit(
        entity_type="execution", entity_id=str(uid), action=action, trace_id=str(uid),
        operator_username=f"node:{who.name}" if isinstance(who, Node) else who.username,
        operator_user_id=None if isinstance(who, Node) else who.user_id,
        after_snapshot={**info, **({"node_id": str(who.id)} if agent else {})},
    ))


def nodes(db: Session) -> list[Node]:
    return [Node.model_validate_json(row.value) for row in db.scalars(
        select(Row).where(Row.key.startswith(NODE)).order_by(Row.key)
    )]


def active(db: Session) -> list[tuple[Row, Job]]:
    rows = db.scalars(select(Row).where(Row.key.startswith(LIVE)))
    return sorted(((r, Job.model_validate_json(r.value)) for r in rows), key=lambda pair: pair[1].created_at)


def public(job: Job) -> dict:
    data = job.model_dump(mode="json", exclude={"lease_hash", "owner_id"})
    if job.deadline is not None and job.deadline <= now():
        data["state"] = "expired"
    return data


def overview(db: Session, offset: int, limit: int) -> dict:
    clock = now()
    agents = [
        {**n.model_dump(mode="json", exclude={"token_hash"}),
         "online": bool(n.enabled and n.last_seen and n.last_seen + TTL > clock)}
        for n in nodes(db)
    ]
    pending = [public(job) for _, job in active(db)]
    scope = Row.key.startswith(DONE)
    past = db.scalars(select(Row).where(scope).order_by(Row.updated_at.desc(), Row.key).limit(limit).offset(offset))
    completed = [public(Job.model_validate_json(row.value)) for row in past]
    return {"nodes": agents, "jobs": pending + completed, "active": len(pending),
            "finished": db.scalar(select(func.count()).select_from(Row).where(scope))}


def save(row: Row, job: Job) -> None:
    row.value = job.model_dump_json()
    row.updated_at = now()


def finish(row: Row, job: Job, state: str, error: str | None = None) -> None:
    job.state, job.error = state, error
    job.completed_at, job.deadline, job.lease_hash = now(), None, None
    row.key = DONE + str(job.id)
    save(row, job)


def release(row: Row, job: Job) -> None:
    if job.attempt >= LIMIT:
        finish(row, job, "failed", "lease_exhausted")
    else:
        job.runner, job.deadline, job.lease_hash, job.state = None, None, None, "queued"
        save(row, job)


def manage(db: Session, actor: AuthPrincipal, command: str, uid: UUID, form: Register | None = None) -> dict:
    lock(db)
    token = secrets.token_urlsafe(32)
    if form:
        existing = nodes(db)
        if len(existing) >= 128 or any(n.name.casefold() == form.name.casefold() for n in existing):
            raise HTTPException(409, "节点名重复或已达 128 个节点")
        node = Node(**form.model_dump(), id=uid, enabled=True, token_hash=digest(token))
        record = Row(key=NODE + str(uid), updated_by=actor.username)
        db.add(record)
    else:
        record = db.get(Row, NODE + str(uid))
        if not record:
            raise HTTPException(404, "节点不存在")
        node = Node.model_validate_json(record.value)
        node.enabled, node.last_seen = command == "rotate", None
        node.capabilities = AgentPoll()
        node.token_hash = digest(token) if node.enabled else ""
        for pending, job in active(db):
            if job.node_id == uid and not node.enabled:
                finish(pending, job, "cancelled", "node_disabled")
                audit(db, job.id, "cancelled", actor, reason="node_disabled")
            elif job.runner == uid:
                release(pending, job)
                audit(db, job.id, "released", actor, reason=command)
    record.value = node.model_dump_json()
    record.updated_by = actor.username
    audit(db, uid, command, actor, name=node.name, pool=node.pool)
    settings_repository.commit(db)
    return {"id": str(uid), **({"token": f"{uid}.{token}"} if node.enabled else {})}


def dispatch(db: Session, actor: AuthPrincipal, form: Dispatch) -> dict:
    lock(db)
    job = enqueue(db, actor, form)
    settings_repository.commit(db)
    return public(job)


def enqueue(db: Session, actor: AuthPrincipal, form: Dispatch) -> Job:
    key = LIVE + str(form.id)
    if db.get(Row, key) or db.get(Row, DONE + str(form.id)):
        raise HTTPException(409, "该任务已提交，请刷新核对")
    if not any(n.enabled and n.pool == form.pool and form.node_id in (None, n.id) for n in nodes(db)):
        raise HTTPException(409, "目标池或节点不可用")
    if len(active(db)) >= 256:
        raise HTTPException(409, "待处理任务已达 256 个，请稍后重试")
    job = Job(**form.model_dump(), created_at=now(), owner=actor.username, owner_id=str(actor.user_id))
    db.add(Row(key=key, value=job.model_dump_json(), updated_by=actor.username))
    audit(db, job.id, "dispatch", actor, kind=job.kind, pool=job.pool)
    db.flush()
    return job


def cancel(db: Session, actor: AuthPrincipal, uid: UUID) -> dict:
    lock(db)
    row = db.get(Row, LIVE + str(uid))
    if row is None:
        raise HTTPException(409, "该任务已结束或不存在")
    job = Job.model_validate_json(row.value)
    finish(row, job, "cancelled")
    audit(db, uid, "cancelled", actor)
    settings_repository.commit(db)
    return public(job)


def authenticate(db: Session, token: str) -> tuple[Row, Node]:
    uid, _, key = token.partition(".")
    invalid = HTTPException(401, "节点凭据无效或已停用")
    if len(uid) != 36 or len(key) != 43 or not token.isascii():
        raise invalid
    row = db.get(Row, NODE + uid)
    if not row:
        raise invalid
    node = Node.model_validate_json(row.value)
    if not node.enabled or str(node.id) != uid or not hmac.compare_digest(node.token_hash, digest(key)):
        raise invalid
    return row, node


def permitted(db: Session, job: Job) -> bool:
    owner = db.get(User, job.owner_id, populate_existing=True)
    return bool(owner and owner.enabled and owner.username == job.owner and owner.role == "admin"
                and not owner.must_change_password)


def eligible(job: Job, node: Node) -> bool:
    if job.state != "queued" or job.pool != node.pool or job.node_id not in (None, node.id):
        return False
    if job.kind == "host":
        return True
    caps = node.capabilities
    names = {"service": caps.services, "archive": caps.archives, "batch": caps.batches,
             "business": caps.businesses}[job.kind]
    return job.alias in names


def poll(db: Session, node: Node, form: AgentPoll) -> dict | None:
    node.capabilities = form
    rows = active(db)
    for row, job in rows:
        if job.created_at + timedelta(hours=1) <= now():
            finish(row, job, "failed", "queue_timeout")
            audit(db, job.id, "failed", node, reason="queue_timeout")
        elif job.deadline and job.deadline <= now():
            release(row, job)
            audit(db, job.id, "lease_expired", node, attempt=job.attempt)
    if any(j.state == "running" and j.runner == node.id for _, j in rows):
        return None
    for row, job in rows:
        if not eligible(job, node):
            continue
        if not permitted(db, job):
            finish(row, job, "cancelled", "permission_revoked")
            audit(db, job.id, "cancelled", node, reason="permission_revoked")
            continue
        token = secrets.token_urlsafe(32)
        job.runner, job.state, job.deadline = node.id, "running", now() + TTL
        job.lease_hash, job.attempt = digest(token), job.attempt + 1
        save(row, job)
        audit(db, job.id, "claim", node, attempt=job.attempt)
        return {"id": str(job.id), "kind": job.kind, "alias": job.alias, "lease": token}
    return None


def report(db: Session, node: Node, form: Lease) -> dict:
    conflict = HTTPException(409, "任务已取消或租约失效")
    row = db.get(Row, LIVE + str(form.id))
    if not row:
        raise conflict
    job = Job.model_validate_json(row.value)
    if (job.state != "running" or job.runner != node.id or not job.lease_hash or not job.deadline
            or job.deadline <= now() or job.created_at + timedelta(hours=1) <= now()
            or not hmac.compare_digest(job.lease_hash, digest(form.lease))):
        raise conflict
    if not permitted(db, job):
        finish(row, job, "cancelled", "permission_revoked")
        audit(db, job.id, "cancelled", node, reason="permission_revoked")
        settings_repository.commit(db)
        raise conflict
    if not isinstance(form, Complete):
        job.deadline = now() + TTL
        save(row, job)
        return {"state": "running"}
    schema = {"host": HostResult, "archive": ArchiveResult, "service": ServiceResult,
              "business": BusinessResult, "batch": BatchResult}[job.kind]
    if form.result is not None and not isinstance(form.result, schema):
        raise HTTPException(422, "结果与任务类型不匹配")
    job.result = form.result
    error = form.error
    if isinstance(form.result, ArchiveResult) and not form.result.verified:
        error = "digest_mismatch"
    if isinstance(form.result, ServiceResult) and form.result.state != "active":
        error = "not_active"
    if isinstance(form.result, BusinessResult) and not 200 <= form.result.http_status < 300:
        error = "business_unhealthy"
    if isinstance(form.result, BatchResult) and form.result.batch_state != "ok":
        error = "batch_" + form.result.batch_state
    finish(row, job, "failed" if error else "succeeded", error)
    audit(db, job.id, job.state, node, error=error)
    return {"state": job.state}


def handle(db: Session, token: str, form: AgentPoll | Lease) -> dict | None:
    authenticate(db, token)
    lock(db)
    row, node = authenticate(db, token)
    output = poll(db, node, form) if isinstance(form, AgentPoll) else report(db, node, form)
    node.last_seen = now()
    row.value = node.model_dump_json()
    settings_repository.commit(db)
    return output
