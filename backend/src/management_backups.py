"""Single-writer backup queue shared by management service replicas."""
from datetime import datetime, timedelta, timezone
import logging
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from src.auth import AuthPrincipal, require_system_admin
from src.config import Settings
from src.database import get_session
from src.models.auth import User
from src.models.platform_data import PlatformDataJob
from src.schemas.platform_data import DataJobCreate, DataJobResponse
from src.services import platform_data_backup as store
from src.services.cmdb_common import add_audit, make_actor
from src.services.crypto import CredentialVault
from src.services.platform_data_snapshot import SnapshotError

router = APIRouter(prefix="/system/data-jobs", tags=["management-data"])
DB = Annotated[Session, Depends(get_session)]
Admin = Annotated[AuthPrincipal, Depends(require_system_admin)]
logger = logging.getLogger(__name__)
ACTIVE = "management"


def _audit(db: Session, job: PlatformDataJob) -> None:
    add_audit(db, "platform_data", job.id, job.status, None,
              {"kind": job.kind, "status": job.status, "error_code": job.error_code},
              make_actor(job.operator_user_id, job.operator_username, job.id))


def _finish(db: Session, job: PlatformDataJob, error: str | None, result: dict[str, object]) -> None:
    job.status = "failed" if error else "completed"
    job.error_code = error
    job.finished_at = datetime.now(timezone.utc)
    job.active_key = None
    job.lease_token, job.lease_expires_at = None, None
    job.result = {**result, "phase": job.status, "progress": 100}
    _audit(db, job)
    db.commit()


def recover_interrupted(db: Session, *, startup: bool = True) -> None:
    expired = PlatformDataJob.lease_expires_at < datetime.now(timezone.utc)
    if startup:
        expired = PlatformDataJob.lease_expires_at.is_(None) | expired
    job = db.scalar(select(PlatformDataJob).where(
        PlatformDataJob.active_key == ACTIVE, expired,
    ).with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if job:
        _finish(db, job, "backup_interrupted", {})


def _reference(db: Session, job_id: str) -> PlatformDataJob:
    reference = db.get(PlatformDataJob, job_id)
    if not reference or reference.kind != "backup" or reference.status != "completed":
        raise SnapshotError("backup_reference_invalid")
    if reference.artifact_directory != str(store.STORAGE_ROOT / "backups"):
        raise SnapshotError("backup_path_invalid")
    return reference


def _perform(db: Session, job: PlatformDataJob, vault: CredentialVault) -> dict[str, object]:
    operator = db.get(User, job.operator_user_id)
    if not operator or not operator.enabled or operator.role != "admin" or operator.must_change_password:
        raise SnapshotError("operator_unavailable")
    path = str(store.STORAGE_ROOT / "backups")
    if job.kind == "backup":
        # Snapshot only management records, never the deployment's runtime configuration.
        public = Settings.model_construct(database_url="", credential_key_version=vault.key_version)
        return store.create_backup(db.get_bind(), public, vault, job.id, path)
    if job.kind == "verify_backup":
        source = _reference(db, str(job.parameters["backup_job_id"]))
        return {**store.verify_backup(vault, source.id, path, source.result), "backup_job_id": source.id}
    raise SnapshotError("backup_kind_invalid")


def _run(factory: sessionmaker[Session], vault: CredentialVault, job_id: str) -> None:
    with factory() as db:
        try:
            job = db.scalar(select(PlatformDataJob).where(
                PlatformDataJob.id == job_id, PlatformDataJob.active_key == ACTIVE,
                PlatformDataJob.status == "queued",
            ).with_for_update())
            if not job:
                return
            job.status, job.started_at = "running", datetime.now(timezone.utc)
            job.lease_expires_at = job.started_at + timedelta(minutes=15)
            job.result = {"phase": "running", "progress": 10}
            db.commit()
            # Keep the write claim until the artifact is verified, even during a rolling restart.
            job = db.scalar(select(PlatformDataJob).where(
                PlatformDataJob.id == job_id, PlatformDataJob.active_key == ACTIVE,
                PlatformDataJob.status == "running",
            ).with_for_update().execution_options(populate_existing=True))
            if job is None:
                return
            result = _perform(db, job, vault)
            _finish(db, job, None, result)
        except Exception as error:
            db.rollback()
            logger.error("Management backup %s failed: %s", job_id, type(error).__name__)
            failed = db.get(PlatformDataJob, job_id, with_for_update=True)
            if failed and failed.active_key == ACTIVE:
                code = str(error) if isinstance(error, SnapshotError) else "backup_failed"
                _finish(db, failed, code, {})


@router.get("")
def jobs(
    db: DB, _actor: Admin, category: Literal["backup"] | None = None,
    limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=2147483647),
) -> dict[str, object]:
    query = select(PlatformDataJob).where(PlatformDataJob.kind.in_(("backup", "verify_backup")))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.scalars(query.order_by(PlatformDataJob.created_at.desc(), PlatformDataJob.id.desc())
                      .offset(offset).limit(limit))
    return {"total": total, "items": [DataJobResponse.model_validate(row) for row in rows]}


@router.post("", status_code=202)
def create(
    payload: DataJobCreate, request: Request, background: BackgroundTasks, db: DB, actor: Admin,
) -> DataJobResponse:
    if payload.kind not in {"backup", "verify_backup"}:
        raise HTTPException(422, "只允许创建和验证备份")
    recover_interrupted(db, startup=False)
    parameters = {}
    if payload.backup_job_id:
        try:
            parameters["backup_job_id"] = _reference(db, str(payload.backup_job_id)).id
        except SnapshotError as error:
            raise HTTPException(409, "请选择已完成的备份任务") from error
    job = PlatformDataJob(
        id=str(uuid4()), kind=payload.kind, status="queued", active_key=ACTIVE,
        lease_token=str(uuid4()), lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
        operator_username=actor.username, operator_user_id=actor.user_id,
        parameters=parameters, result={"progress": 0, "phase": "queued"},
        artifact_directory=str(store.STORAGE_ROOT / "backups"),
    )
    db.add(job)
    _audit(db, job)
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(409, "已有备份或验证任务执行中") from error
    except SQLAlchemyError:
        db.rollback()
        raise
    state = request.app.state
    background.add_task(_run, state.session_factory, state.credential_vault, job.id)
    return DataJobResponse.model_validate(job)
