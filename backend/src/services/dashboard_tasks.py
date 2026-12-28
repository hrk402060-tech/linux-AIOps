from collections.abc import Iterator
from typing import Any

from sqlalchemy import Select, func, literal, null
from sqlalchemy.orm import Session

from src.models.baseline import BaselineStatus, BaselineTask
from src.models.credential_risk import CredentialRiskStatus, CredentialRiskTask
from src.models.exposure import ExposureStatus, ExposureTask
from src.models.scan_task import ScanSchedule, ScanStatus, ScanTask
from src.services.dashboard_access import DashboardScope
from src.services.scan_task_lifecycle import not_removed


def task_summary(
    session: Session, scope: DashboardScope, scans: dict[str, int],
) -> dict[str, int]:
    models = (
        (BaselineTask, (BaselineStatus.QUEUED, BaselineStatus.SCANNING, BaselineStatus.AGGREGATING)),
        (ExposureTask, (ExposureStatus.QUEUED, ExposureStatus.SCANNING, ExposureStatus.AGGREGATING)),
        (CredentialRiskTask, (CredentialRiskStatus.QUEUED, CredentialRiskStatus.ASSESSING,
                              CredentialRiskStatus.AGGREGATING)),
    )
    running = scans["queued"] + scans["running"]
    for model, active in models:
        running += session.scalar(scope.tasks(model).with_only_columns(
            func.count(model.id),
        ).where(model.status.in_(active))) or 0
    enabled = session.scalar(scope.tasks(ScanSchedule).with_only_columns(
        func.count(ScanSchedule.id),
    ).where(ScanSchedule.enabled.is_(True))) or 0
    return {"running_tasks": running, "enabled_schedules": int(enabled)}


def failed_task_queries(scope: DashboardScope) -> Iterator[Select[Any]]:
    models = (
        (ScanTask, ScanStatus.FAILED, "漏洞扫描"),
        (BaselineTask, BaselineStatus.FAILED, "基线检查"),
        (ExposureTask, ExposureStatus.FAILED, "暴露面检测"),
        (CredentialRiskTask, CredentialRiskStatus.FAILED, "弱口令评估"),
    )
    for model, failed_status, label in models:
        # Keep one empty branch so a task-only query still has a schema with no grants.
        if model is not ScanTask and scope.task_ids is not None and not scope.task_ids.get(model):
            continue
        statement = scope.tasks(model).where(model.status == failed_status)
        if model is ScanTask:
            statement = statement.where(ScanTask.archived.is_(False), not_removed())
        yield statement.with_only_columns(
            model.id, literal("task").label("kind"), model.name.label("title"),
            literal("high").label("severity"), literal("failed").label("status"),
            model.updated_at.label("occurred_at"), null().label("asset_id"), null().label("asset_name"),
            literal(f"{label} · 执行失败").label("detail"), null().label("last_value"), null().label("threshold"),
        )
