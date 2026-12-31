from datetime import datetime, timedelta, timezone
import hmac
import json
import logging
import secrets
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from src.config import Settings
from src.models.cmdb import CmdbChangeAudit
from src.models.platform_data import PlatformDataJob
from src.schemas.platform_data import DataCleanupPreview, DataJobCreate, DataJobResponse
from src.services import platform_data_cleanup, platform_settings
from src.services.platform_data_backup import backup_directory
from src.services.platform_data_snapshot import MAX_ROWS, MAX_SNAPSHOT_BYTES

logger = logging.getLogger(__name__)
# A backend restart voids any outstanding manual confirmation.
_PREVIEW_KEY = secrets.token_bytes(32)
_PREVIEW_TTL = timedelta(minutes=5)


def policy(session: Session, settings: Settings) -> dict[str, object]:
    return platform_settings.read_all(session, settings)["storage"]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _token(scope: dict[str, object], operator: str, user_id: str | None) -> str:
    body = json.dumps([operator, user_id, scope], sort_keys=True, separators=(",", ":"))
    return hmac.digest(_PREVIEW_KEY, body.encode(), "sha256").hex()


def preview(session: Session, settings: Settings, operator: str, user_id: str | None) -> dict[str, object]:
    now = _now()
    scope = platform_data_cleanup.preview(session, int(policy(session, settings)["retention_days"]), now)
    scope["expires_at"] = (now + _PREVIEW_TTL).isoformat()
    return {**scope, "confirmation_token": _token(scope, operator, user_id)}


def _approved_cutoff(
    session: Session, days: int, approved: DataCleanupPreview, operator: str, user_id: str | None,
) -> str:
    now = _now()
    error = "清理预览已失效或数据范围已变化，请重新统计清理范围"
    if (days != approved.retention_days or approved.total <= 0
            or approved.cutoff_at.tzinfo is None or approved.expires_at.tzinfo is None):
        raise ValueError(error)
    if approved.cutoff_at.year not in range(1970, 9900) or approved.expires_at.year not in range(1970, 9900):
        raise ValueError(error)
    cutoff = approved.cutoff_at.astimezone(timezone.utc)
    expires = approved.expires_at.astimezone(timezone.utc)
    if not (now - _PREVIEW_TTL < cutoff + timedelta(days=days) <= now < expires):
        raise ValueError(error)
    scope = approved.model_dump(exclude={"confirmation_token"})
    scope.update(cutoff_at=cutoff.isoformat(), expires_at=expires.isoformat())
    if not hmac.compare_digest(_token(scope, operator, user_id), approved.confirmation_token):
        raise ValueError(error)
    current = platform_data_cleanup.preview(session, days, cutoff + timedelta(days=days))
    if current["counts"] != approved.model_dump()["counts"] or current["total"] != approved.total or _now() >= expires:
        raise ValueError(error)
    return cutoff.isoformat()


def serialize(item: PlatformDataJob) -> dict[str, object]:
    return DataJobResponse.model_validate(item).model_dump(mode="json")


def list_jobs(
    session: Session, category: str | None = None, limit: int | None = None, offset: int | None = None,
) -> dict[str, object]:
    query = select(PlatformDataJob)
    if category:
        kinds = ("cleanup",) if category == "cleanup" else ("backup", "verify_backup")
        query = query.where(PlatformDataJob.kind.in_(kinds))
    items = session.scalars(query.order_by(
        PlatformDataJob.created_at.desc(), PlatformDataJob.id.desc(),
    ).offset(offset or 0).limit(limit or 50))
    result: dict[str, object] = {"items": [serialize(item) for item in items]}
    if category or limit is not None or offset is not None:
        result["total"] = session.scalar(select(func.count()).select_from(query.subquery()))
    return result


def audit(session: Session, job: PlatformDataJob, action: str) -> None:
    session.add(CmdbChangeAudit(
        id=str(uuid4()), entity_type="platform_data", entity_id=job.id,
        action=action, operator_username=job.operator_username,
        operator_user_id=job.operator_user_id, trace_id=job.id,
        before_snapshot=None,
        after_snapshot={"kind": job.kind, "status": job.status, "error_code": job.error_code},
    ))


def enqueue(
    session: Session, settings: Settings, payload: DataJobCreate,
    operator: str, operator_user_id: str | None,
) -> PlatformDataJob:
    storage = policy(session, settings)
    parameters: dict[str, object] = {"retention_days": storage["retention_days"]}
    directory = None
    if payload.kind == "cleanup":
        days = int(storage["retention_days"])
        if payload.preview is not None:
            parameters["cutoff_at"] = _approved_cutoff(session, days, payload.preview, operator, operator_user_id)
        elif operator == "system" and operator_user_id is None:
            parameters["cutoff_at"] = (_now() - timedelta(days=days)).isoformat()
        else:
            raise ValueError("缺少有效预览，请重新统计清理范围")
    elif payload.kind == "backup":
        directory = str(backup_directory(str(storage["backup_path"])))
    else:
        reference = session.get(PlatformDataJob, str(payload.backup_job_id))
        if reference is None or reference.kind != "backup" or reference.status != "completed":
            raise ValueError("请选择已完成的备份任务")
        parameters["backup_job_id"] = reference.id
        directory = reference.artifact_directory
    item = PlatformDataJob(
        id=str(uuid4()), kind=payload.kind, status="queued", active_key="storage",
        operator_username=operator, operator_user_id=operator_user_id,
        parameters=parameters,
        result={"progress": 0, "phase": "queued",
                "limits": {"max_rows": MAX_ROWS, "max_snapshot_bytes": MAX_SNAPSHOT_BYTES}},
        artifact_directory=directory,
    )
    session.add(item)
    audit(session, item, "queued")
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise ValueError("已有数据任务排队或执行中，请等待完成") from error
    except SQLAlchemyError:
        session.rollback()
        logger.warning("Platform data job enqueue failed")
        raise
    return item
