"""One ticket per trusted backend process. Credentials stay in the control plane."""
import argparse
import asyncio
from datetime import timedelta
import logging
import signal
from threading import Event

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.datastructures import State

from src.auth import AuthPrincipal
from src.models.scan_task import ScanStatus
from src.services import asset_access, control_queue as queue, patch_fleet_worker as worker
from src.services import patch_fleets, scan_tasks
from src.services.scan_task_lifecycle import lock_for_write

log = logging.getLogger(__name__)


def review(db: Session, ticket: queue.Ticket) -> str:
    task = scan_tasks.get_task(db, ticket.reference)
    if not task:
        raise ValueError("missing")
    task = lock_for_write(db, task)
    if task.archived or not task.read_only or task.updated_at.isoformat() != ticket.version:
        raise ValueError("changed")
    asset_access.require_background_assets(db, ticket.owner, ticket.owner_id, task.asset_ids, feature="scans")
    count = len(task.asset_ids)
    if not count or len(task.asset_snapshot) != count:
        raise ValueError("incomplete")
    if task.status == ScanStatus.QUEUED:
        return f"排队任务范围核验通过，{count} 台资产，未启动采集"
    if (task.status != ScanStatus.COMPLETED or not task.result_summary or not task.report_content
            or not task.finished_at or not task.started_at or task.finished_at < task.started_at):
        raise ValueError("missing report")
    return f"已核对报告、起止时间和授权范围，{count} 台资产"


def wave(runtime: State, authority: worker.Authority, ticket: queue.Ticket) -> None:
    with runtime.session_factory() as db:
        fleet = patch_fleets.fetch(db, ticket.reference)
        if str(fleet.version) != ticket.version or fleet.state not in patch_fleets.ACTIVE or fleet.stalled():
            raise ValueError("stale")
    worker.work(runtime.session_factory, authority, ticket.reference, int(ticket.version), ticket.reason)
    with runtime.session_factory() as db:
        fleet = patch_fleets.fetch(db, ticket.reference)
        if fleet.state in patch_fleets.ACTIVE | {"uncertain"}:
            ticket.state, ticket.message = "unknown", "批次结果待核对，禁止重放"
        elif fleet.state == "blocked":
            ticket.state, ticket.message = "blocked", "批次已停止，请检查原计划"
        else:
            ticket.state, ticket.message = "done", "已处理，请核对原计划回执"


def blocked(db: Session, ticket: queue.Ticket, actor: AuthPrincipal) -> None:
    ticket.state, ticket.message = "blocked", "授权过期、目标变化或任务不可用"
    if ticket.kind == "review":
        return
    fleet = patch_fleets.fetch(db, ticket.reference, write=True)
    if str(fleet.version) == ticket.version and fleet.state in patch_fleets.ACTIVE:
        fleet.state, fleet.issue = "blocked", ticket.message
        patch_fleets.save(db, fleet, actor, "dispatch_blocked", fleet.issue)


def once(runtime: State, pool: str, name: str) -> bool:
    with runtime.session_factory() as db:
        queue.heartbeat(db, pool, name)
        ticket = queue.claim(db, pool, name)
        if not ticket:
            return False
        actor = AuthPrincipal(ticket.owner, "admin", ticket.owner_id, "session")
        auth = worker.Authority(actor, ticket.session_id, ticket.access_revision,
                                runtime.runtime_settings, runtime.credential_vault)
        try:
            auth.verify(db)
            if ticket.created_at + timedelta(minutes=5) <= queue.now():
                raise ValueError("expired")
            if ticket.kind == "review":
                ticket.message, ticket.state = review(db, ticket), "done"
            else:
                db.rollback()
                wave(runtime, auth, ticket)
        except (HTTPException, ValueError, PermissionError) as exc:
            log.warning("Control task %s blocked (%s)", ticket.id, type(exc).__name__)
            db.rollback()
            blocked(db, ticket, actor)
        except Exception as exc:
            db.rollback()
            log.error("Control task %s interrupted (%s)", ticket.id, type(exc).__name__)
            ticket.state, ticket.message = "unknown", "处理结果不明，请核对原任务，禁止重放"
        queue.finish(db, ticket)
        return True


def embedded_tick(runtime: State) -> bool:
    return once(runtime, "platform", "backend")


async def run(runtime: State, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            if await asyncio.to_thread(embedded_tick, runtime):
                continue
        except Exception as exc:
            log.error("Embedded control worker failed (%s)", type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=10)
        except TimeoutError:
            continue


def main() -> None:
    from src.main import app
    parser = argparse.ArgumentParser(description="受信平台任务工作进程")
    parser.add_argument("--pool", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if args.pool == "platform":
        parser.error("platform 为内置节点池，请使用其他名称")
    queue.Worker(pool=args.pool, name=args.name, at=queue.now())
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    while not stop.is_set():
        try:
            claimed = once(app.state, args.pool, args.name)
        except SQLAlchemyError as exc:
            log.error("Worker storage unavailable (%s)", type(exc).__name__)
            if args.once:
                raise
            claimed = False
        if args.once:
            return
        if not claimed:
            stop.wait(5)


if __name__ == "__main__":
    main()
