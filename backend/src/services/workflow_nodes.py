"""Bind each distributed step to a server-generated job in the workflow transaction."""
from datetime import timedelta
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.models.platform_setting import PlatformSetting
from src.schemas.automation_workflows import Run, Step
from src.schemas.execution_nodes import Dispatch, Job
from src.services import execution_nodes as nodes
from src.services.workflow_assets import WorkflowConflict


def authorize(db: Session, actor: AuthPrincipal) -> None:
    if not actor.user_id or actor.auth_type != "session" or actor.must_change_password:
        raise HTTPException(403, "派发节点任务需要管理员登录会话")
    nodes.lock(db)


def dispatch(db: Session, run: Run, steps: list[Step], actor: AuthPrincipal) -> None:
    for step in steps:
        if not step.task or run.states[step.id] != "ready" or step.id in run.jobs:
            continue
        task = Dispatch(id=uuid4(), **step.task.model_dump())
        if not any(n.enabled and n.pool == task.pool and task.alias in (
            n.capabilities.businesses if task.kind == "business" else n.capabilities.batches
        ) for n in nodes.nodes(db)):
            raise WorkflowConflict(f"节点池未登记该业务：{task.pool} / {task.alias}")
        run.jobs[step.id] = nodes.enqueue(db, actor, task).id


def receipt(db: Session, run: Run, step: Step) -> tuple[bool, str]:
    uid = run.jobs[step.id]
    pending = db.get(PlatformSetting, nodes.LIVE + str(uid))
    row = pending or db.get(PlatformSetting, nodes.DONE + str(uid))
    if not row or not step.task:
        raise WorkflowConflict("找不到本轮节点任务，请核对执行记录")
    job = Job.model_validate_json(row.value)
    if (uid != job.id or job.created_at < run.started_at
            or (job.kind, job.pool, job.alias) != (step.task.kind, step.task.pool, step.task.alias)):
        raise WorkflowConflict("节点回执与本次流程不匹配")
    if pending:
        if job.created_at + timedelta(hours=1) > nodes.now():
            raise WorkflowConflict("任务尚未结束，请稍后核对")
        nodes.finish(pending, job, "failed", "queue_timeout")
    passed = job.state == "succeeded" and job.result is not None
    label = "通过" if passed else "未通过"
    return passed, f"节点任务 {uid} · {job.pool} / {job.alias} · {label}"


def cancel(db: Session, run: Run, actor: AuthPrincipal) -> None:
    for uid in run.jobs.values():
        row = db.get(PlatformSetting, nodes.LIVE + str(uid))
        if row is not None:
            nodes.finish(row, Job.model_validate_json(row.value), "cancelled")
            nodes.audit(db, uid, "cancelled", actor, reason="workflow_cancelled")
