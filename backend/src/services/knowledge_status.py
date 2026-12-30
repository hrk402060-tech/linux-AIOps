"""Combine live, durable and legacy observations without inferring a scheduled batch."""

from datetime import datetime, timedelta, timezone
import logging
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.models.knowledge import KnowledgeSyncRun as Run
from src.services import knowledge_rounds

logger = logging.getLogger(__name__)
_ONLINE = Run.mode.in_(("official_https_api", "online"))
_SUCCESS = and_(Run.status == "completed", Run.finished_at >= Run.started_at)
_FAILURE = and_(Run.status == "failed", Run.finished_at >= Run.started_at)
_UNFINISHED = and_(Run.status == "running", Run.finished_at.is_(None))


def _utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _empty(basis: str, status: str) -> dict[str, object]:
    return {
        "basis": basis, "status": status, "started_at": None, "finished_at": None,
        "success_count": None, "failed_count": None, "unfinished_count": None,
    }


def _period_start(latest: datetime, seconds: int) -> datetime:
    local = _utc(latest).astimezone(ZoneInfo("Asia/Shanghai"))
    anchor = local.replace(hour=2, minute=0, second=0, microsecond=0)
    if local < anchor:
        anchor -= timedelta(days=1)
    interval = timedelta(seconds=seconds)
    return _utc(anchor + ((local - anchor) // interval) * interval)


def read_history(
    session: Session, interval: int, *, include_counts: bool,
) -> tuple[str | None, dict[str, object] | None]:
    latest, success = session.execute(select(
        func.max(Run.started_at), func.max(case((_SUCCESS, Run.finished_at))),
    ).where(_ONLINE)).one()
    last_success = _utc(success).isoformat() if success else None
    if not include_counts:
        return last_success, None
    if latest is None:
        return last_success, _empty("history", "no_records")

    # Manual and scheduled online runs have no persisted batch identifier.
    # Count records, never infer completeness or a scheduled result from them.
    start, end, total, completed, failed, pending = session.execute(select(
        func.min(Run.started_at), func.max(Run.finished_at), func.count(),
        func.count(case((_SUCCESS, 1))), func.count(case((_FAILURE, 1))), func.count(case((_UNFINISHED, 1))),
    ).where(_ONLINE, Run.started_at >= _period_start(latest, interval), Run.started_at <= latest)).one()
    return last_success, {
        "basis": "history", "status": "unknown",
        "started_at": _utc(start).isoformat() if start else None,
        "finished_at": _utc(end).isoformat() if end and completed + failed == total else None,
        "success_count": completed or None, "failed_count": failed or None,
        "unfinished_count": pending or None,
    }


def add_observations(session: Session, state: dict[str, object], interval: int) -> bool:
    try:
        available = knowledge_rounds.restore(session, state)
    except SQLAlchemyError as exc:
        session.rollback()
        logger.warning("Knowledge rounds unavailable: %s", type(exc).__name__)
        state.setdefault("round", _empty("unavailable", "unknown"))
        available = False
    current = state.get("round")
    if isinstance(current, dict) and current["status"] == "running" and state["loop_status"] != "running":
        current["status"] = "unknown"
    try:
        success, history = read_history(session, interval, include_counts=current is None)
    except SQLAlchemyError as exc:
        session.rollback()
        logger.warning("Knowledge history unavailable: %s", type(exc).__name__)
        state["last_source_success_at"] = None
        state.setdefault("round", _empty("unavailable", "unknown"))
        return False
    state["last_source_success_at"] = success
    if history is not None:
        state["round"] = history
    return available and not (isinstance(current, dict) and current.get("persistence_failed"))
