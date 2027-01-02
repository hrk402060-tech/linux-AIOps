"""Claim one occurrence before network I/O. A restart never replays a claimed occurrence."""
import asyncio
from datetime import datetime, timedelta, timezone
import logging
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from src.models.auth import User
from src.models.platform_setting import PlatformSetting
from src.services import asset_access, probe_policy, probes
from src.services.probe_plans import PREFIX, Plan, lock_probe

logger = logging.getLogger(__name__)


def _due(db: Session, now: datetime) -> list[tuple[str, str, Plan]]:
    due: list[tuple[str, str, Plan]] = []
    rows = db.execute(select(PlatformSetting.key, PlatformSetting.value).where(
        PlatformSetting.key.startswith(PREFIX),
    ))
    for key, value in rows:
        try:
            plan = Plan.model_validate_json(value)
        except ValueError:
            logger.error("Invalid saved probe schedule: %s", key)
            continue
        if plan.interval_minutes and plan.next_at and plan.next_at <= now:
            due.append((key, value, plan))
    return sorted(due, key=lambda row: (row[2].next_at, row[0]))[:8]


def _claim(db: Session, key: str, previous: str, plan: Plan, now: datetime) -> bool:
    assert plan.interval_minutes is not None
    plan.next_at = now + timedelta(minutes=plan.interval_minutes)
    plan.last_at, plan.last_status = now, "running"
    updated = db.execute(
        update(PlatformSetting).where(PlatformSetting.key == key, PlatformSetting.value == previous)
        .values(value=plan.model_dump_json())
    )
    db.commit()
    return updated.rowcount == 1


def _execute(db: Session, key: str, plan: Plan, fallback: str) -> None:
    uid = key[len(PREFIX):]
    probe = lock_probe(db, uid)
    row = db.get(PlatformSetting, key, populate_existing=True, with_for_update=True)
    if not row or row.value != plan.model_dump_json():
        return
    try:
        owner = db.get(User, plan.owner_id)
        if not owner or owner.role != "admin":
            raise PermissionError("Schedule owner is no longer an administrator")
        asset_access.require_background_assets(db, plan.owner, plan.owner_id, [probe.asset_id], feature="probes")
        allowed = probe_policy.resolve_allowed_cidrs(db, fallback)
        run = probes.measure(db, probe, plan.owner, allowed, plan.address)
        plan.last_status = run.status
    except (PermissionError, ValueError):
        plan.version += 1
        plan.interval_minutes, plan.next_at, plan.last_status = None, None, "blocked"
        probes._audit(db, probe, "schedule_blocked", plan.owner, str(uuid4()), plan.public())
    row.value = plan.model_dump_json()
    db.commit()


def tick(
    factory: sessionmaker[Session], fallback: str, now: datetime, stop: asyncio.Event | None = None,
) -> None:
    with factory() as db:
        due = _due(db, now)
    for key, value, plan in due:
        if stop is not None and stop.is_set():
            return
        try:
            with factory() as db:
                if _claim(db, key, value, plan, max(now, datetime.now(timezone.utc))):
                    _execute(db, key, plan, fallback)
        except (LookupError, SQLAlchemyError):
            logger.exception("Probe schedule transaction failed: %s", key)


async def run_scheduler(factory: sessionmaker[Session], fallback: str, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=10)
            return
        except TimeoutError:
            if stop.is_set():
                return
        try:
            await asyncio.to_thread(tick, factory, fallback, datetime.now(timezone.utc), stop)
        except Exception:
            logger.exception("Probe schedule check failed")
