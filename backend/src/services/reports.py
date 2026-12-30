import hashlib
import logging
from collections.abc import Iterator
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, defer, load_only

from src.models.report import ScanReport
from src.models.scan_task import ScanStatus, ScanTask
from src.models.vulnerability import VulnerabilityCase, VulnerabilityFinding
from src.schemas.report import ReportCreate, ReportPage, ReportResponse
from src.services import report_documents
from src.services.asset_access import all_assets_visible, evidence_asset_ids

logger = logging.getLogger(__name__)


class ReportConflictError(ValueError):
    pass


def list_reports(
    session: Session, visible_asset_ids: set[str] | None = None
) -> list[ScanReport]:
    return list(_visible_reports(session, visible_asset_ids, index_only=False))


def _task_targets(session: Session) -> dict[str, set[str]]:
    # Resolve each task once, including findings not yet copied to its snapshots.
    task_ids = select(ScanReport.scan_task_id)
    tasks = select(
        ScanTask.id, ScanTask.asset_ids, ScanTask.asset_snapshot, ScanTask.findings,
    ).where(ScanTask.id.in_(task_ids))
    targets = {
        task_id: evidence_asset_ids(ids or [], assets or [], findings or [])
        for task_id, ids, assets, findings in session.execute(tasks.execution_options(yield_per=32))
    }
    if not targets:
        return {}
    evidence = select(VulnerabilityFinding.scan_task_id, VulnerabilityFinding.asset_id).where(
        VulnerabilityFinding.scan_task_id.in_(task_ids),
    ).distinct()
    for task_id, asset_id in session.execute(evidence.execution_options(yield_per=512)):
        if task_id in targets:
            targets[task_id].add(asset_id)
    return targets


def _visible_reports(
    session: Session, visible_asset_ids: set[str] | None, *, index_only: bool,
) -> Iterator[ScanReport]:
    if visible_asset_ids is not None and not visible_asset_ids:
        return
    targets = _task_targets(session) if visible_asset_ids is not None else None
    query = select(ScanReport).order_by(ScanReport.created_at.desc(), ScanReport.id.desc())
    if index_only:
        columns = [ScanReport.id, ScanReport.scan_task_id, ScanReport.scan_task_name,
                   ScanReport.asset_snapshot, ScanReport.format, ScanReport.status]
        if targets is not None:
            columns.append(ScanReport.finding_snapshot)
        query = query.options(load_only(*columns, raiseload=True))
    else:
        query = query.options(defer(ScanReport.file_content, raiseload=True))
    for report in session.scalars(query.execution_options(yield_per=32)):
        if targets is not None:
            task_targets = targets.get(report.scan_task_id)
            if task_targets is None or not all_assets_visible(_report_snapshot_ids(report) | task_targets, visible_asset_ids):
                continue
        yield report


def report_page(
    session: Session, visible_asset_ids: set[str] | None, *, offset: int, limit: int, q: str = "",
    asset_id: str | None = None, report_format: str | None = None, report_status: str | None = None,
) -> ReportPage:
    summary = {"total": 0, "pdf": 0, "docx": 0, "failed": 0}
    assets: dict[str, dict[str, str]] = {}
    selected: list[str] = []
    total = 0
    keyword = q.strip().casefold()
    # Totals and filter choices span all authorized reports, not only the current page.
    for row in _visible_reports(session, visible_asset_ids, index_only=True):
        summary["total"] += 1
        summary[row.format] += 1
        summary["failed"] += int(row.status == "failed")
        for asset in row.asset_snapshot:
            if asset.get("id"):
                assets.setdefault(str(asset["id"]), {
                    key: str(asset[key]) for key in ("id", "name", "host") if asset.get(key)
                })
        if (report_format and row.format != report_format) or (report_status and row.status != report_status):
            continue
        if asset_id and not any(asset.get("id") == asset_id for asset in row.asset_snapshot):
            continue
        if keyword:
            content = " ".join([row.scan_task_name, *(
                f"{asset.get('name') or ''} {asset.get('host') or ''}" for asset in row.asset_snapshot
            )])
            if keyword not in content.casefold():
                continue
        if offset <= total < offset + limit:
            selected.append(row.id)
        total += 1
    items = []
    if selected:
        records = session.scalars(select(ScanReport).options(defer(ScanReport.file_content, raiseload=True)).where(
            ScanReport.id.in_(selected),
        ).order_by(ScanReport.created_at.desc(), ScanReport.id.desc()))
        items = [ReportResponse.model_validate(report) for report in records]
    return ReportPage(items=items, total=total, summary=summary, assets=list(assets.values()))


def get_report(session: Session, report_id: str, *, include_file: bool = False) -> ScanReport | None:
    options = () if include_file else (defer(ScanReport.file_content, raiseload=True),)
    return session.get(ScanReport, report_id, options=options)


def _report_snapshot_ids(report: ScanReport) -> set[str]:
    return evidence_asset_ids(
        [], report.asset_snapshot or [], report.finding_snapshot or [],
    )


def report_asset_ids(session: Session, report: ScanReport) -> set[str]:
    snapshot_ids = _report_snapshot_ids(report)
    task = session.get(ScanTask, report.scan_task_id)
    if task is not None:
        snapshot_ids.update(task_report_asset_ids(session, task))
    return snapshot_ids


def task_report_asset_ids(session: Session, task: ScanTask) -> set[str]:
    targets = evidence_asset_ids(
        task.asset_ids or [], task.asset_snapshot or [], task.findings or [],
    )
    targets.update(session.scalars(select(VulnerabilityFinding.asset_id).where(
        VulnerabilityFinding.scan_task_id == task.id,
    )))
    return targets


def create_report(session: Session, payload: ReportCreate) -> ScanReport:
    task = session.get(ScanTask, payload.scan_task_id)
    if task is None:
        raise ReportConflictError("扫描任务不存在")
    if task.status != ScanStatus.COMPLETED:
        raise ReportConflictError("仅已完成的扫描任务可以生成报告")
    report = ScanReport(
        id=str(uuid4()), scan_task_id=task.id, scan_task_name=task.name,
        format=payload.format, status="queued", asset_snapshot=task.asset_snapshot,
        knowledge_version=task.knowledge_version,
        vulnerability_summary=_summary(task.result_summary),
        finding_snapshot=_finding_snapshot(session, task), generated_by=payload.operator.strip(),
        audit_history=[_audit("created", payload.operator, "报告生成任务已创建")],
    )
    session.add(report)
    session.flush()
    return generate_report(session, report, payload.operator)


def _claim_generation(session: Session, report: ScanReport) -> None:
    if report.status not in {"queued", "failed"}:
        raise ReportConflictError("仅排队或失败的报告可以生成")
    # Every finished attempt appends an audit. A failed retry can otherwise look
    # identical to the previous failure by the time a competing UPDATE runs.
    dialect = session.get_bind().dialect.name
    count = func.json_length if dialect in {"mysql", "mariadb"} else func.json_array_length
    report_id = report.id
    try:
        result = session.execute(update(ScanReport).where(
            ScanReport.id == report_id, ScanReport.status == report.status,
            count(ScanReport.audit_history) == len(report.audit_history),
        ).values(status="generating", error_message=None).execution_options(synchronize_session=False))
        if result.rowcount != 1:
            session.rollback()
            raise ReportConflictError("报告状态已变化，请刷新后重试")
        # Keep the claim in the result transaction so interruption rolls it back.
        session.expire(report, ["status", "error_message"])
    except SQLAlchemyError as exc:
        session.rollback()
        logger.error("Failed to claim report %s: %s", report_id, type(exc).__name__)
        raise


def generate_report(session: Session, report: ScanReport, operator: str) -> ScanReport:
    _claim_generation(session, report)
    try:
        content = report_documents.build_document(
            report.format, report.scan_task_name, _metadata(report),
            report.vulnerability_summary, report.finding_snapshot,
        )
        report.file_name = f"scan-report-{report.id}.{report.format}"
        report.file_content = content
        report.file_size = len(content)
        report.sha256 = hashlib.sha256(content).hexdigest()
        report.status = "completed"
        report.completed_at = datetime.now(timezone.utc)
        report.audit_history = [
            *report.audit_history, _audit("generated", operator, "报告文件已生成")
        ]
    except Exception as exc:
        logger.error("Report generation failed for %s: %s", report.id, type(exc).__name__)
        report.status = "failed"
        report.error_message = "报告文件生成失败，请重试"
        report.audit_history = [
            *report.audit_history, _audit("failed", operator, report.error_message)
        ]
    session.commit()
    session.refresh(report)
    return report


def record_download(session: Session, report: ScanReport, operator: str) -> bytes:
    if report.status != "completed" or report.file_content is None:
        raise ReportConflictError("报告文件尚未生成")
    # Lock the current file by incrementing its counter. Re-read only the
    # changing fields under that lock, including on MySQL REPEATABLE READ.
    result = session.execute(update(ScanReport).where(
        ScanReport.id == report.id, ScanReport.status == "completed",
        ScanReport.sha256 == report.sha256, ScanReport.file_content.is_not(None),
    ).values(download_count=ScanReport.download_count + 1).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        session.rollback()
        raise ReportConflictError("报告状态已变化，请刷新后重试")
    session.refresh(report, ["download_count", "audit_history"], with_for_update=True)
    report.audit_history = [
        *report.audit_history, _audit("downloaded", operator, "报告文件已下载")
    ]
    content = report.file_content
    session.commit()
    return content


def _finding_snapshot(session: Session, task: ScanTask) -> list[dict[str, object]]:
    rows = session.execute(
        select(VulnerabilityFinding, VulnerabilityCase.status)
        .join(VulnerabilityCase, VulnerabilityFinding.case_id == VulnerabilityCase.id)
        .where(VulnerabilityFinding.scan_task_id == task.id)
    ).all()
    if rows:
        return [_record_snapshot(finding, disposition) for finding, disposition in rows]
    return [{**item, "disposition_status": "open"} for item in task.findings]


def _record_snapshot(finding: VulnerabilityFinding, disposition: str) -> dict[str, object]:
    keys = (
        "asset_id", "asset_name", "cve_id", "advisory_id", "title", "severity",
        "package_name", "installed_version", "fixed_version", "source_name",
        "vendor_url", "conclusion", "confidence", "evidence_chain",
    )
    return {key: getattr(finding, key) for key in keys} | {"disposition_status": disposition}


def _summary(value: dict[str, object] | None) -> dict[str, int]:
    source = value or {}
    return {
        key: int(source.get(key, 0))
        for key in ("critical", "high", "medium", "low", "manual_confirmation")
    }


def _metadata(report: ScanReport) -> dict[str, str]:
    assets = "、".join(str(item.get("name", "未知资产")) for item in report.asset_snapshot)
    return {
        "扫描任务": report.scan_task_name,
        "目标资产": assets or "无",
        "知识库版本": report.knowledge_version or "未发布",
        "生成时间": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "判定原则": "厂商公告优先，无法确认 backport 时需人工确认",
        "扫描策略": "只读、非破坏",
    }


def _audit(action: str, operator: str, detail: str) -> dict[str, str]:
    return {
        "action": action, "operator": operator.strip(), "detail": detail,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }
