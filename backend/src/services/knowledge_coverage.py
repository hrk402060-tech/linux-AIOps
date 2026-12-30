from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from src.models.knowledge import KnowledgeAdvisory, KnowledgeSource, KnowledgeSyncRun
from src.schemas.knowledge import KnowledgeCoverageResponse, KnowledgeCoverageSourceResponse, KnowledgeHealth
from src.services import knowledge


class _RunSummary(NamedTuple):
    status: str
    last_success: datetime | None


def _latest_runs(session: Session) -> dict[str, _RunSummary]:
    # The history page is capped; a busy source must not evict other sources' last attempts.
    run = KnowledgeSyncRun
    ranked = select(
        run.source_name, run.status, run.started_at, run.id,
        func.row_number().over(
            partition_by=run.source_name, order_by=(run.started_at.desc(), run.id.desc()),
        ).label("position"),
        func.max(case((run.status == "completed", run.finished_at))).over(
            partition_by=run.source_name,
        ).label("last_success"),
    ).subquery().c
    rows = session.execute(
        select(ranked.source_name, ranked.status, ranked.last_success)
        .where(ranked.position == 1).order_by(ranked.started_at.desc(), ranked.id.desc())
    )
    return {name: _RunSummary(status, success) for name, status, success in rows}


def get_coverage(session: Session) -> KnowledgeCoverageResponse:
    sources = session.scalars(select(KnowledgeSource).order_by(KnowledgeSource.priority, KnowledgeSource.name))
    advisories = knowledge.list_advisories(session)
    runs = _latest_runs(session)
    return KnowledgeCoverageResponse(
        completeness_note="当前知识库仅覆盖已成功发布的数据源，不代表所有 Linux 漏洞。",
        publication_policy="stage_validate_publish",
        failure_policy="retain_active_release_and_alert",
        critical_check_interval_hours=4,
        sources=[_coverage_row(source, advisories, runs.get(source.name)) for source in sources],
    )


def _coverage_row(
    source: KnowledgeSource,
    advisories: list[KnowledgeAdvisory],
    latest_run: _RunSummary | None,
) -> KnowledgeCoverageSourceResponse:
    matched = [item for item in advisories if item.source_name == source.name]
    online = source.sync_mode in {"online_secondary", "vendor_official_api"}
    success_at, is_stale, stale_hours = _source_status(source, latest_run)
    health = _coverage_health(latest_run, success_at, is_stale)
    return KnowledgeCoverageSourceResponse(
        source_id=source.id, source_name=source.name, provider=source.provider,
        os_families=sorted({item.os_family for item in matched}), sync_mode=source.sync_mode,
        advisory_count=len(matched),
        latest_advisory_at=max((item.updated_at for item in matched), default=None),
        last_success_at=success_at, latest_sync_status=latest_run.status if latest_run else None,
        health=health, is_stale=is_stale, has_alert=health != "healthy",
        stale_after_hours=stale_hours, daily_schedule=source.schedule,
        critical_check_interval_hours=4 if online else None,
    )


def _source_status(
    source: KnowledgeSource, latest: _RunSummary | None,
) -> tuple[datetime | None, bool, int]:
    stale_hours = 48 if source.sync_mode in {"online_secondary", "vendor_official_api"} else 720
    success_at = (latest and latest.last_success) or source.last_sync_at
    is_stale = success_at is None or _as_utc(success_at) < (
        datetime.now(timezone.utc) - timedelta(hours=stale_hours)
    )
    return success_at, is_stale, stale_hours


def read_health(
    session: Session,
) -> tuple[str | None, list[tuple[str, datetime | None]]]:
    # The application seeds sources at startup. Dashboard reads must not seed or commit.
    runs = _latest_runs(session)
    health = []
    for source in session.scalars(select(KnowledgeSource)):
        latest = runs.get(source.name)
        success_at, stale, _ = _source_status(source, latest)
        health.append((_coverage_health(latest, success_at, stale), success_at))
    return next(iter(runs.values())).status if runs else None, health


def _coverage_health(
    latest_run: _RunSummary | None, success_at: datetime | None, is_stale: bool
) -> KnowledgeHealth:
    if latest_run is not None and latest_run.status == "failed":
        return "failed"
    if success_at is None:
        return "never_synced"
    return "stale" if is_stale else "healthy"


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
