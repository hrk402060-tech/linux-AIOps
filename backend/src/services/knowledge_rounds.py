"""Durable scheduled observations, independent of source and manual run transactions."""

import asyncio
from dataclasses import asdict
from datetime import datetime, timezone
import logging

from sqlalchemy import case, func, select, true, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from src.models.knowledge import KnowledgeSyncRound as Round
from src.services.scheduler_health import RoundProgress, SchedulerHealth

logger = logging.getLogger(__name__)


def save_progress(factory: sessionmaker[Session], progress: RoundProgress) -> None:
    values = asdict(progress)
    observed = Round.success_count + Round.failed_count + Round.skipped_count
    advance = update(Round).where(
        Round.id == progress.id, Round.finished_at.is_(None),
        observed < progress.planned_count - progress.pending,
    ).values(**values)
    try:
        with factory.begin() as session:
            if session.execute(advance).rowcount == 0 and session.get(Round, progress.id) is None:
                session.add(Round(**values))
    except IntegrityError:
        # A timed-out first write may have inserted this ID concurrently.
        with factory.begin() as session:
            if session.get(Round, progress.id) is None:
                raise
            session.execute(advance)


async def observe(
    factory: sessionmaker[Session], health: SchedulerHealth, progress: RoundProgress | None,
) -> None:
    if progress is None:
        return
    try:
        await asyncio.wait_for(asyncio.to_thread(save_progress, factory, progress), timeout=2)
    except Exception as exc:
        logger.warning("Knowledge observation not confirmed: %s", type(exc).__name__)
        health.record_persistence(progress, failed=True)
    else:
        health.record_persistence(progress, failed=False)


def _utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _progress(row: Round) -> RoundProgress:
    return RoundProgress(
        id=row.id, started_at=_utc(row.started_at), planned_count=row.planned_count,
        success_count=row.success_count, failed_count=row.failed_count, skipped_count=row.skipped_count,
        finished_at=_utc(row.finished_at) if row.finished_at else None,
        last_error_at=_utc(row.last_error_at) if row.last_error_at else None,
    )


def restore(session: Session, state: dict[str, object]) -> bool:
    """Return false for an abandoned round. A stored row never proves liveness."""
    succeeded = (Round.failed_count == 0) & (Round.success_count > 0)
    milestones = select(
        func.max(case((succeeded, Round.finished_at))).label("success"),
        func.max(Round.last_error_at).label("error"),
    ).subquery()
    row = session.execute(
        select(Round, milestones.c.success, milestones.c.error).join(milestones, true())
        .order_by(Round.started_at.desc(), Round.id.desc()).limit(1)
    ).first()
    if not row:
        return True
    latest, success, error = row
    for key, stamp in (("last_success_at", success), ("last_error_at", error)):
        if stamp and not state.get(key):
            state[key] = _utc(stamp).isoformat()
    if state["status"] == "waiting" and state["last_error_at"] and (
        not state["last_success_at"] or str(state["last_error_at"]) >= str(state["last_success_at"])
    ):
        state["status"] = "error"
    current = state.get("round")
    if isinstance(current, dict):
        # The worker thread can still finish after the bounded observation wait.
        if current.get("persistence_failed") and current == {
            **_progress(latest).snapshot(), "persistence_failed": True,
        }:
            current.pop("persistence_failed")
        return True
    progress = _progress(latest)
    state["round"] = progress.snapshot(persisted=True)
    return progress.finished_at is not None
