import logging
import time
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from src.models.knowledge import KnowledgeBackfillJob, KnowledgeSource
from src.schemas.knowledge import KnowledgeBackfillCreate
from src.services import knowledge, knowledge_publish, openeuler_sync
from src.services.official_http import download_budget
from src.services.openeuler_sync import fetch_page

ACTIVE_STATUSES = {"queued", "running"}
logger = logging.getLogger(__name__)


class BackfillConflictError(ValueError):
    pass


def list_jobs(session: Session) -> list[KnowledgeBackfillJob]:
    return list(session.scalars(select(KnowledgeBackfillJob).order_by(
        KnowledgeBackfillJob.created_at.desc()
    ).limit(20)))


def create_job(session: Session, payload: KnowledgeBackfillCreate) -> KnowledgeBackfillJob:
    active = session.scalar(select(KnowledgeBackfillJob.id).where(
        KnowledgeBackfillJob.status.in_(ACTIVE_STATUSES)
    ).limit(1))
    if active is not None:
        raise BackfillConflictError("已有历史回填任务正在执行")
    source = session.scalar(select(KnowledgeSource).where(
        KnowledgeSource.name == openeuler_sync.SOURCE_NAME
    ))
    if source is None:
        raise BackfillConflictError("openEuler 数据源不存在")
    job = KnowledgeBackfillJob(
        id=str(uuid4()), source_id=source.id, status="queued", current_page=1,
        batch_size=payload.batch_size, delay_seconds=payload.delay_seconds,
        processed_notices=0, published_advisories=0,
    )
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def resume_job(session: Session, job_id: str) -> KnowledgeBackfillJob:
    job = session.get(KnowledgeBackfillJob, job_id, with_for_update=True, populate_existing=True)
    if job is None:
        raise BackfillConflictError("历史回填任务不存在")
    if job.status not in {"failed", "cancelled"}:
        raise BackfillConflictError("仅失败或已取消任务可以续跑")
    active = session.scalar(select(KnowledgeBackfillJob.id).where(
        KnowledgeBackfillJob.status.in_(ACTIVE_STATUSES),
        KnowledgeBackfillJob.id != job.id,
    ).limit(1))
    if active is not None:
        raise BackfillConflictError("已有历史回填任务正在执行")
    job.status = "queued"
    job.error_message = None
    job.finished_at = None
    session.commit()
    session.refresh(job)
    return job


def cancel_job(session: Session, job_id: str) -> KnowledgeBackfillJob:
    job = session.get(KnowledgeBackfillJob, job_id, with_for_update=True, populate_existing=True)
    if job is None:
        raise BackfillConflictError("历史回填任务不存在")
    if job.status not in ACTIVE_STATUSES:
        raise BackfillConflictError("仅排队或运行中的任务可以取消")
    job.status = "cancelled"
    job.finished_at = datetime.now(timezone.utc)
    session.commit()
    session.refresh(job)
    return job


def execute_backfill(
    session_factory: sessionmaker[Session], job_id: str, queued_at: datetime | None = None,
) -> None:
    attempt = datetime.now(timezone.utc)
    # A cancelled job may already have been queued again under the same id.
    queued = and_(
        KnowledgeBackfillJob.status == "queued",
        KnowledgeBackfillJob.updated_at == queued_at if queued_at is not None
        else KnowledgeBackfillJob.updated_at <= attempt,
    )
    running = and_(
        KnowledgeBackfillJob.status == "running", KnowledgeBackfillJob.started_at == attempt,
    )
    claimed = False
    try:
        with session_factory() as session:
            claim = session.execute(update(KnowledgeBackfillJob).where(
                KnowledgeBackfillJob.id == job_id, queued,
            ).values(status="running", started_at=attempt))
            if claim.rowcount != 1:
                return
            session.commit()
            claimed = True
            while True:
                job = session.scalar(select(KnowledgeBackfillJob).where(
                    KnowledgeBackfillJob.id == job_id, running,
                ).with_for_update().execution_options(populate_existing=True))
                if job is None:
                    return
                if job.total_pages is not None and job.current_page > job.total_pages:
                    job.status, job.finished_at = "completed", datetime.now(timezone.utc)
                    session.commit()
                    return
                _process_page(session, job)
                if job.status != "running":
                    return
                if job.delay_seconds:
                    time.sleep(job.delay_seconds)
    except Exception as exc:
        logger.warning("Knowledge backfill failed: %s", type(exc).__name__)
        reason = knowledge_publish.sync_failure_message(exc, openeuler_sync.SOURCE_NAME)
        message = f"{reason}，可从当前页续跑"
        with session_factory() as recovery:
            recovery.execute(update(KnowledgeBackfillJob).where(
                KnowledgeBackfillJob.id == job_id,
                running if claimed else or_(queued, running),
            ).values(status="failed", error_message=message, finished_at=datetime.now(timezone.utc)))
            recovery.commit()


def _process_page(session: Session, job: KnowledgeBackfillJob) -> None:
    page, attempt, batch = job.current_page, job.started_at, job.batch_size
    session.rollback()  # Do not hold a connection during vendor I/O.
    with download_budget():
        package, total_pages, notice_count = fetch_page(page, batch)
    session.refresh(job, with_for_update=True)
    if job.status != "running" or job.current_page != page or job.started_at != attempt:
        return
    source = session.get(KnowledgeSource, job.source_id)
    if source is None:
        raise knowledge.KnowledgeImportError("openEuler 数据源已不存在")
    run = knowledge_publish.start_source_run(session, source, "official_history_backfill", commit=False)
    release = knowledge_publish.publish_source_package(
        session, source, package, run, "official-https-api", commit=False,
    )
    job.total_pages = total_pages
    job.processed_notices += notice_count
    job.published_advisories += len(package.advisories)
    job.current_page += 1
    job.last_release_id = release.id
    if job.current_page > total_pages:
        job.status, job.finished_at = "completed", datetime.now(timezone.utc)
    session.commit()


def recover_interrupted_jobs(session: Session) -> int:
    jobs = list(session.scalars(select(KnowledgeBackfillJob).where(
        KnowledgeBackfillJob.status.in_(ACTIVE_STATUSES)
    )))
    now = datetime.now(timezone.utc)
    for job in jobs:
        stage = "排队" if job.status == "queued" else "运行"
        job.error_message = f"服务重启导致{stage}中断，可从当前页续跑"
        job.status = "failed"
        job.finished_at = now
    if jobs:
        session.commit()
    return len(jobs)


def serialize_job(job: KnowledgeBackfillJob) -> dict[str, object]:
    if job.total_pages is None:
        progress = 0
    elif job.status == "completed":
        progress = 100
    else:
        progress = min(99, round((job.current_page - 1) * 100 / job.total_pages))
    return {
        column.name: getattr(job, column.name) for column in job.__table__.columns
    } | {"progress": progress}
