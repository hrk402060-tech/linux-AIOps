from datetime import datetime, timezone
from graphlib import TopologicalSorter

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.models.platform_data import PlatformDataJob as Job
from src.schemas.automation_workflows import Command, Event, Run, Step, Workflow, condition, guarded
from src.services import workflow_assets, workflow_nodes
from src.services.workflow_assets import WorkflowConflict


def backup_receipt(db: Session) -> tuple[bool, str]:
    # Never silently accept a successful older backup or an earlier verification.
    latest = select(Job).order_by(Job.created_at.desc(), Job.id.desc()).limit(1)
    source = db.scalar(latest.where(Job.kind == "backup"))
    if not source or source.status != "completed" or not source.finished_at or source.error_code:
        return False, "最新备份未成功完成，请核对平台备份记录"
    receipt = db.scalar(latest.where(
        Job.kind == "verify_backup", Job.parameters["backup_job_id"].as_string() == source.id,
    ))
    if (not receipt or receipt.status != "completed" or receipt.error_code or not receipt.finished_at
            or receipt.finished_at < source.finished_at):
        return False, "最新备份缺少成功的复验回执，请在平台设置中复验"
    return True, f"备份 {source.id} 的最新复验回执已通过"


def record(run: Run, step: Step, actor: str, passed: bool, message: str) -> None:
    if len(run.events) >= 64:
        raise WorkflowConflict("本次运行已达到 64 条记录上限，请终止后重新运行")
    run.states[step.id] = "passed" if passed else "failed"
    run.events.append(Event(
        step_id=step.id, passed=passed, message=message, actor=actor, at=datetime.now(timezone.utc),
    ))


def advance(db: Session, steps: list[Step], run: Run, actor: str, healthy: bool) -> None:
    by_id = {step.id: step for step in steps}
    graph = {step.id: step.depends_on for step in steps}
    receipt = None
    final = guarded(steps)
    for key in TopologicalSorter(graph).static_order():
        step = by_id[key]
        if run.states[key] in {"passed", "failed"}:
            continue
        required = condition(step, run.states)
        run.states[key] = required if final or required != "skipped" else "blocked"
        if required != "ready":
            continue
        if step.kind == "health":
            record(run, step, actor, healthy, "平台调度器运行正常" if healthy else "平台调度器未运行，请核对平台状态")
        elif step.kind == "backup_receipt":
            receipt = receipt or backup_receipt(db)
            record(run, step, actor, *receipt)
    if final and "failed" in run.states.values():
        # An independent automatic failure may occur later in the ordering.
        for key in TopologicalSorter(graph).static_order():
            if run.states[key] in {"ready", "blocked", "skipped"}:
                run.states[key] = condition(by_id[key], run.states)


def finish(db: Session, item: Workflow, run: Run, actor: AuthPrincipal) -> None:
    states = set(run.states.values())
    if not guarded(item.steps):
        run.status = "failed" if "failed" in states else "completed" if states == {"passed"} else "waiting"
        return
    if "failed" in states:
        workflow_assets.revert(db, item, run, actor)
    if run.batch and run.batch.status == "conflict":
        run.status = "rollback_conflict"
    elif "ready" in states:
        run.status = "waiting"
    elif "failed" in states:
        run.status = "rolled_back" if run.batch else "failed_final"
    else:
        run.status = "completed"


def decide(db: Session, item: Workflow, run: Run, command: Command, actor: AuthPrincipal) -> None:
    step = next((step for step in item.steps if step.id == command.step_id), None)
    if not step or run.states[step.id] not in {"ready", "failed"}:
        raise WorkflowConflict("当前步骤已完成或前置任务尚未通过")
    if guarded(item.steps) and run.states[step.id] != "ready":
        raise WorkflowConflict("已选定分支，请另启一次运行")
    if step.task and command.action == "collect":
        record(run, step, actor.username, *workflow_nodes.receipt(db, run, step))
    elif step.kind == "asset_group" and command.action == "apply" and command.targets:
        workflow_assets.apply(db, item, run, actor, step, command.targets)
        record(run, step, actor.username, True, f"已核对 {len(command.targets)} 台资产，目标组：{step.group_name}")
    elif step.kind == "manual" and command.action in {"confirm", "reject"}:
        passed = command.action == "confirm"
        record(run, step, actor.username, passed, "人工核验通过" if passed else "人工核验未通过")
    elif step.kind != "manual" and command.action == "retry" and run.states[step.id] == "failed":
        run.states[step.id] = "ready"
    else:
        raise WorkflowConflict("当前步骤不支持该操作")


def transition(db: Session, item: Workflow, command: Command, actor: AuthPrincipal, healthy: bool) -> Run:
    if any(s.task for s in item.steps):
        workflow_nodes.authorize(db, actor)
    current = item.run
    if command.action == "start":
        if current and current.status in {"waiting", "failed"}:
            raise WorkflowConflict("请先完成或终止当前运行")
        current = Run(number=current.number + 1 if current else 1, started_at=datetime.now(timezone.utc),
                      started_by=actor.username, states={step.id: "blocked" for step in item.steps})
    elif not current or current.status not in {"waiting", "failed"}:
        raise WorkflowConflict("当前流程没有进行中的运行")
    elif command.action == "cancel":
        workflow_nodes.cancel(db, current, actor)
        workflow_assets.revert(db, item, current, actor)
        current.status = "rollback_conflict" if current.batch and current.batch.status == "conflict" else "cancelled"
        current.stopped_by, current.stopped_at = actor.username, datetime.now(timezone.utc)
        return current
    else:
        decide(db, item, current, command, actor)
    advance(db, item.steps, current, actor.username, healthy)
    workflow_nodes.dispatch(db, current, item.steps, actor)
    finish(db, item, current, actor)
    return current
