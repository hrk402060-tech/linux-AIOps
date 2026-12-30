from dataclasses import dataclass
from typing import Literal, TypeVar

from sqlalchemy import Select, String, and_, func, literal, or_, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session, load_only
from sqlalchemy.sql.elements import ColumnElement

from src.models.asset import Asset, AssetLifecycleStatus
from src.models.baseline import BaselineStatus, BaselineTask
from src.models.credential_risk import CredentialRiskTask
from src.models.exposure import ExposureStatus, ExposureTask
from src.models.incident import Incident
from src.models.scan_task import ScanSchedule, ScanStatus, ScanTask
from src.models.vulnerability import VulnerabilityFinding
from src.services.asset_access import all_assets_visible, evidence_asset_ids
from src.services.scan_task_lifecycle import not_removed

DashboardSection = Literal["operations", "services", "history"]
AttentionKind = Literal["alert", "monitoring", "incident", "task", "probe"]
ACTIVE_WORKFLOW_STATUSES = ("open", "acknowledged", "in_progress")
RECENT_SCAN_LIMIT = 5
TaskRecord = TypeVar(
    "TaskRecord", ScanTask, BaselineTask, ExposureTask, ScanSchedule, CredentialRiskTask,
)


def _bind_ids(dialect: str, ids: set[str]) -> set[str] | Select[tuple[str]]:
    # The same grant list can appear in several branches of one statement.
    if dialect == "postgresql" and len(ids) >= 1000:
        values = literal(sorted(ids), type_=ARRAY(String()))
        return select(func.unnest(values, type_=String()))
    return ids


@dataclass(frozen=True)
class DashboardScope:
    asset_ids: set[str] | None
    task_ids: dict[type[object], set[str]] | None
    dialect: str = ""

    @property
    def asset_filter(self) -> set[str] | Select[tuple[str]] | None:
        return None if self.asset_ids is None else _bind_ids(self.dialect, self.asset_ids)

    def tasks(self, model: type[TaskRecord]) -> Select[tuple[TaskRecord]]:
        statement = select(model)
        if self.task_ids is not None:
            ids = _bind_ids(self.dialect, self.task_ids.get(model, set()))
            statement = statement.where(model.id.in_(ids))
        return statement

    def incidents(self, statement: Select[tuple[Incident]]) -> Select[tuple[Incident]]:
        if self.task_ids is None:
            return statement
        return statement.where(
            Incident.asset_id.in_(_bind_ids(self.dialect, self.asset_ids or set())),
            or_(Incident.task_id.is_(None), Incident.task_id.in_(
                _bind_ids(self.dialect, self.task_ids.get(ScanTask, set())),
            )),
        )


def _current_assets(session: Session, allowed: set[str]) -> set[str]:
    ids = _bind_ids(session.get_bind().dialect.name, allowed)
    return set(session.scalars(select(Asset.id).where(
        Asset.id.in_(ids), Asset.lifecycle_status != AssetLifecycleStatus.ARCHIVED,
    )))


def resolve_scope(
    session: Session, allowed: set[str] | None, section: DashboardSection | None = None,
) -> DashboardScope:
    if allowed is None:
        return DashboardScope(None, None, session.get_bind().dialect.name)
    if section == "history":
        return DashboardScope(allowed, {ScanTask: _visible_tasks(session, ScanTask, allowed, recent=True)})
    current = _current_assets(session, allowed)
    if section == "services":
        return DashboardScope(current, {})
    tasks = {model: _visible_tasks(session, model, allowed) for model in (
        ScanTask, BaselineTask, ExposureTask, ScanSchedule,
    )}
    # Credential-only assessments have no trustworthy per-asset ownership.
    tasks[CredentialRiskTask] = set()
    return DashboardScope(current, tasks, session.get_bind().dialect.name)


def resolve_attention_scope(
    session: Session, allowed: set[str] | None, kind: AttentionKind | None,
) -> DashboardScope:
    if allowed is None:
        return DashboardScope(None, None, session.get_bind().dialect.name)
    dialect = session.get_bind().dialect.name
    current = _current_assets(session, allowed) if kind in (None, "probe") else allowed
    tasks: dict[type[object], set[str]] = {}
    scan_filters: list[ColumnElement[bool]] = []
    if kind in (None, "incident"):
        # A linked scan need not have failed. Its complete evidence must still be visible.
        linked = select(Incident.task_id).join(Asset, Asset.id == Incident.asset_id).where(
            Incident.asset_id.in_(_bind_ids(dialect, current)), Incident.status.in_(ACTIVE_WORKFLOW_STATUSES),
            Asset.lifecycle_status == AssetLifecycleStatus.ENABLED, Incident.task_id.is_not(None),
        )
        scan_filters.append(ScanTask.id.in_(linked))
    if kind in (None, "task"):
        scan_filters.append(and_(
            ScanTask.status == ScanStatus.FAILED, ScanTask.archived.is_(False), not_removed(),
        ))
        for model, status in ((BaselineTask, BaselineStatus.FAILED), (ExposureTask, ExposureStatus.FAILED)):
            tasks[model] = _visible_tasks(session, model, allowed, condition=model.status == status)
    if scan_filters:
        tasks[ScanTask] = _visible_tasks(session, ScanTask, allowed, condition=or_(*scan_filters))
    return DashboardScope(current, tasks, dialect)


def _visible_tasks(
    session: Session, model: type[TaskRecord], allowed: set[str], *, recent: bool = False,
    condition: ColumnElement[bool] | None = None,
) -> set[str]:
    if not allowed:
        return set()
    result = set()
    columns = [model.id, model.asset_ids, model.asset_snapshot]
    statement = select(model).execution_options(yield_per=32)
    if condition is not None:
        statement = statement.where(condition)
    if model is ScanTask:
        columns.append(ScanTask.findings)
        statement = statement.where(~select(VulnerabilityFinding.id).where(
            VulnerabilityFinding.scan_task_id == ScanTask.id,
            VulnerabilityFinding.asset_id.not_in(_bind_ids(session.get_bind().dialect.name, allowed)),
        ).exists())
        if recent:
            statement = statement.where(ScanTask.archived.is_(False), not_removed()).order_by(
                ScanTask.created_at.desc(), ScanTask.id,
            )
    elif model in (BaselineTask, ExposureTask):
        columns.append(model.results)
    with session.scalars(statement.options(load_only(*columns))) as tasks:
        for task in tasks:
            evidence = task.findings if isinstance(task, ScanTask) else (
                task.results if isinstance(task, BaselineTask | ExposureTask) else []
            )
            if all_assets_visible(evidence_asset_ids(
                task.asset_ids or [], task.asset_snapshot or [], evidence or [],
            ), allowed):
                result.add(task.id)
                if recent and len(result) == RECENT_SCAN_LIMIT:
                    break
    return result
