"""Opt-in retention of completed job rows, independent of scheduled monitoring cleanup."""
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import hmac
import json

from sqlalchemy import case, delete, func, inspect, select
from sqlalchemy.orm import Session, aliased

from src.models.platform_data import PlatformDataJob as Job
from src.schemas.platform_data import DataCleanupPreview, HistoryScope
from src.services.platform_data_snapshot import SnapshotError

KIND = "history_cleanup"
LABELS = {"cleanup_runs": "已完成的清理记录", "verification_runs": "已完成的备份验证记录"}
TTL = timedelta(minutes=5)
LIMIT = 100_000
BATCH = 500
INVALID = "清理预览已失效或数据范围已变化，请重新统计清理范围"
Signer = Callable[[dict[str, object], str, str | None], str]
Clock = Callable[[], datetime]


def _utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _closed() -> tuple:
    return (Job.status == "completed", Job.finished_at.is_not(None), Job.error_code.is_(None),
            Job.active_key.is_(None), Job.lease_token.is_(None), Job.lease_expires_at.is_(None))


def _targets(db: Session, scope: HistoryScope, cutoff: datetime) -> tuple[list[str], str]:
    # Rank BEFORE filtering on age. The most recent successful job in each group is retained.
    if scope == "cleanup_runs":
        group = case((Job.kind == KIND, Job.parameters["scope"].as_string()), else_=Job.kind)
        query = select(Job.id, Job.finished_at, group.label("source")).where(
            (Job.kind == "cleanup") | ((Job.kind == KIND) & group.in_(LABELS)),
        )
    elif scope == "verification_runs":
        source = aliased(Job)
        group = Job.parameters["backup_job_id"].as_string()
        query = select(Job.id, Job.finished_at, group.label("source")).join(
            source, source.id == group,
        ).where(Job.kind == "verify_backup", source.kind == "backup", source.status == "completed")
    else:
        raise SnapshotError("history_scope_invalid")
    position = func.row_number().over(
        partition_by=group, order_by=(Job.finished_at.desc(), Job.created_at.desc(), Job.id.desc()),
    )
    ranked = query.where(*_closed()).add_columns(position.label("position")).subquery()
    rows = db.execute(select(ranked.c.id, ranked.c.source, ranked.c.finished_at).where(
        ranked.c.position > 1, ranked.c.finished_at < cutoff,
    ).order_by(ranked.c.id).limit(LIMIT + 1))
    ids = []
    digest = sha256()
    for identifier, source_id, finished in rows:
        if len(ids) >= LIMIT:
            raise SnapshotError("cleanup_row_count_limit")
        ids.append(identifier)
        digest.update(json.dumps([identifier, source_id, _utc(finished).isoformat()]).encode())
    return ids, digest.hexdigest()


def _counts(scope: HistoryScope, total: int) -> list[dict[str, object]]:
    return [{"resource": scope, "label": LABELS[scope], "count": total}]


def _summary(scope: HistoryScope, days: int, cutoff: datetime, total: int) -> dict[str, object]:
    return {
        "scope": scope, "retention_days": days, "cutoff_at": cutoff.isoformat(),
        "counts": _counts(scope, total), "total": total,
        "expires_at": (cutoff + timedelta(days=days) + TTL).isoformat(),
    }


def preview(db: Session, scope: HistoryScope, days: int, now: datetime, operator: str,
            user_id: str | None, sign: Signer) -> dict[str, object]:
    if not 30 <= days <= 3650:
        raise ValueError(INVALID)
    cutoff = now - timedelta(days=days)
    ids, digest = _targets(db, scope, cutoff)
    body = _summary(scope, days, cutoff, len(ids))
    token = sign({**body, "selection": digest}, operator, user_id)
    return {**body, "confirmation_token": token}


def approve(db: Session, approved: DataCleanupPreview, operator: str,
            user_id: str | None, sign: Signer, now: Clock) -> dict[str, object]:
    scope, days = approved.scope, approved.retention_days
    if (not scope or not 30 <= days <= 3650 or approved.total == 0 or approved.cutoff_at.tzinfo is None
            or approved.expires_at.tzinfo is None or approved.cutoff_at.year not in range(1970, 9900)
            or approved.expires_at.year not in range(1970, 9900)):
        raise ValueError(INVALID)
    cutoff = _utc(approved.cutoff_at)
    issued = cutoff + timedelta(days=days)
    if not issued <= now() < issued + TTL:
        raise ValueError(INVALID)
    ids, digest = _targets(db, scope, cutoff)
    body = _summary(scope, days, cutoff, len(ids))
    received = approved.model_dump(exclude={"confirmation_token"})
    received.update(cutoff_at=cutoff.isoformat(), expires_at=_utc(approved.expires_at).isoformat())
    if (body != received or now() >= issued + TTL
            or not hmac.compare_digest(approved.confirmation_token, sign({**body, "selection": digest}, operator, user_id))):
        raise ValueError(INVALID)
    # Neither a reusable client confirmation nor the legacy monitoring cutoff is stored.
    parameters = {"scope": scope, "retention_days": days, "history_before": cutoff.isoformat(),
                  "total": len(ids), "selection": digest}
    return {**parameters, "approval": sign(parameters, operator, user_id)}


def _lock(db: Session, ids: list[str]) -> None:
    for offset in range(0, len(ids), BATCH):
        batch = ids[offset:offset + BATCH]
        locked = db.scalars(select(Job.id).where(Job.id.in_(batch), *_closed()).order_by(Job.id).with_for_update())
        if list(locked) != batch:
            raise SnapshotError("history_selection_changed")


def _check_references(db: Session) -> None:
    # The current schema has no references to job rows. Fail closed if a future
    # migration introduces a cascade or SET NULL that could modify another record.
    for references in inspect(db.connection()).get_multi_foreign_keys().values():
        if any(reference["referred_table"] == Job.__tablename__ for reference in references):
            raise SnapshotError("history_reference_present")


def execute(db: Session, job: Job, sign: Signer, now: Clock) -> dict[str, object]:
    parameters = dict(job.parameters)
    signature = parameters.pop("approval", "")
    if not hmac.compare_digest(signature, sign(parameters, job.operator_username, job.operator_user_id)):
        raise SnapshotError("history_preview_invalid")
    scope, days = parameters["scope"], parameters["retention_days"]
    cutoff = datetime.fromisoformat(parameters["history_before"])
    issued = cutoff + timedelta(days=days)
    if not issued <= now() < issued + TTL:
        raise SnapshotError("history_preview_expired")
    ids, digest = _targets(db, scope, cutoff)
    if not ids or len(ids) != parameters["total"] or digest != parameters["selection"]:
        raise SnapshotError("history_selection_changed")
    _lock(db, ids)
    _check_references(db)
    if _targets(db, scope, cutoff) != (ids, digest):
        raise SnapshotError("history_selection_changed")
    for offset in range(0, len(ids), BATCH):
        if now() >= issued + TTL:
            raise SnapshotError("history_preview_expired")
        batch = ids[offset:offset + BATCH]
        result = db.execute(delete(Job).where(Job.id.in_(batch), *_closed(), Job.finished_at < cutoff)
                            .execution_options(synchronize_session=False))
        if result.rowcount != len(batch):
            raise SnapshotError("history_selection_changed")
    if now() >= issued + TTL:
        raise SnapshotError("history_preview_expired")
    return {"scope": scope, "retention_days": days, "counts": _counts(scope, len(ids)), "total": len(ids)}
