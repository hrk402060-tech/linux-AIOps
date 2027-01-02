"""Resolve the latest complete scan group and verified batch receipt on the server."""
from collections import defaultdict
from dataclasses import dataclass
import json
import logging

from fastapi import HTTPException
from sqlalchemy import func, select, tuple_
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.models.asset import Asset
from src.models.vulnerability import VulnerabilityCase as Case, VulnerabilityFinding as Finding
from src.services import asset_access, patch_execution, patch_history, rpm_patch

LIMIT = 12
_log = logging.getLogger(__name__)
_STALE = "建议或整批回执已变化，请刷新并重新核对全部软件包"
Group = tuple[str, str, str]


@dataclass
class Batch:
    asset: Asset
    findings: list[Finding]
    cases: dict[str, Case]
    rollback_id: str | None
    fleet_id: str | None = None

    @property
    def ids(self) -> str:
        return _members(self.findings)


def _members(findings: list[Finding]) -> str:
    return json.dumps(sorted(item.id for item in findings), separators=(",", ":"))


def _group(item: Finding) -> Group:
    return item.asset_id, item.cve_id, item.scan_task_id


def _groups(session: Session, keys: set[Group]) -> dict[Group, list[Finding]]:
    result: dict[Group, list[Finding]] = defaultdict(list)
    if keys:
        columns = (Finding.asset_id, Finding.cve_id, Finding.scan_task_id)
        ranked = select(Finding.id, func.row_number().over(
            partition_by=columns, order_by=Finding.id,
        ).label("pos")).where(tuple_(*columns).in_(keys)).subquery()
        rows = session.scalars(select(Finding).join(ranked, ranked.c.id == Finding.id).where(
            ranked.c.pos <= LIMIT + 1,
        ).order_by(Finding.id))
        for item in rows:
            result[_group(item)].append(item)
    return result


def _lock(session: Session, asset_id: str, ids: list[str]) -> tuple[Asset, list[Finding], dict[str, Case]]:
    try:
        asset = session.get(Asset, asset_id, with_for_update={"nowait": True}, populate_existing=True)
        findings = list(session.scalars(select(Finding).where(
            Finding.asset_id == asset_id, Finding.id.in_(ids),
        ).order_by(Finding.id).execution_options(populate_existing=True).with_for_update(nowait=True)))
        cases = {row.id: row for row in session.scalars(select(Case).where(
            Case.asset_id == asset_id, Case.id.in_([item.case_id for item in findings]),
        ).order_by(Case.id).execution_options(populate_existing=True).with_for_update(nowait=True))}
    except OperationalError as error:
        _log.warning("Could not lock package batch on asset %s (%s)", asset_id, type(error).__name__)
        raise HTTPException(409, "服务器或漏洞记录正在处理，请刷新后再试") from error
    if not asset or len(findings) != len(ids) or len({row.package_name for row in findings}) != len(ids):
        raise HTTPException(409, "请选择同一资产上不同的已安装软件包，禁止重复或混选")
    return asset, findings, cases


def _require_latest(session: Session, batch: Batch) -> None:
    selected = {row.cve_id for row in batch.findings}
    ranked = select(Finding.cve_id, Finding.scan_task_id, func.row_number().over(
        partition_by=Finding.cve_id, order_by=(Finding.detected_at.desc(), Finding.id.desc()),
    ).label("pos")).where(Finding.asset_id == batch.asset.id, Finding.cve_id.in_(selected)).subquery()
    latest = {(batch.asset.id, cve, scan) for cve, scan in session.execute(
        select(ranked.c.cve_id, ranked.c.scan_task_id).where(ranked.c.pos == 1)
    )}
    complete = [item for items in _groups(session, latest).values() for item in items]
    if _members(complete) != batch.ids:
        raise HTTPException(409, "须选择最新扫描中同一漏洞的全部软件包，请刷新后重新核对")


def receipt(asset: Asset, item: Finding, case: Case) -> patch_history.Event | None:
    if case.status != "pending_verification":
        return None
    history = (event for event in reversed(case.audit_history) if event.get("status") not in {
        "patch_batch_preflight", "patch_rollback_blocked",
    })
    if next(history, {}).get("status") != "pending_verification":
        return None
    for event in history:
        if event.get("status") != "patch_applied" or not event.get("batch_id"):
            return None
        if event.get("finding_id") != item.id:
            continue
        if any(event.get(key) != value for key, value in patch_history._identity(asset, item).items()):
            return None
        apt = asset.os_family in patch_history.APT_SYSTEMS
        normalize = (lambda value: value) if apt else rpm_patch.normalize
        if (event.get("before"), event.get("verified_version")) != (
            normalize(item.installed_version), normalize(item.fixed_version),
        ):
            return None
        if event.get("manager") not in ({"apt"} if apt else {"dnf", "yum"}):
            return None
        return event if event.get("peer") and event.get("arch") else None
    return None


def resolve(
    session: Session, principal: AuthPrincipal, ids: list[str], rollback_id: str | None, *, reserved: str | None = None,
    fleet_id: str | None = None,
) -> Batch:
    asset_id = session.scalar(select(Finding.asset_id).where(Finding.id == ids[0]))
    if not asset_id:
        raise HTTPException(409, _STALE)
    asset_access.require_asset(session, principal, asset_id, ssh=True)
    batch = Batch(*_lock(session, asset_id, ids), rollback_id, fleet_id)
    _require_latest(session, batch)
    for item in batch.findings:
        case = batch.cases.get(item.case_id or "")
        if not case or case.cve_id != item.cve_id:
            raise HTTPException(409, _STALE)
        issue = patch_execution.advice_issue(batch.asset, item)
        if issue:
            raise HTTPException(409, issue)
        if reserved:
            if (case.status != "pending_verification" or not case.audit_history
                    or case.audit_history[-1].get("reservation") != reserved):
                raise HTTPException(409, _STALE)
        elif rollback_id:
            event = receipt(batch.asset, item, case)
            if (not event or event.get("batch_id") != rollback_id or event.get("batch_members") != batch.ids
                    or event.get("fleet_id") != fleet_id):
                raise HTTPException(409, _STALE)
        elif case.status != "open" or patch_history.latest_change(case, item):
            raise HTTPException(409, _STALE)
    return batch


def _summary(item: Finding, case: Case) -> dict[str, str | None]:
    event = patch_history.latest_change(case, item) or {}
    return {
        "name": item.package_name, "before": item.installed_version, "after": item.fixed_version,
        "observed": event.get("observed_version"), "arch": event.get("observed_arch"),
    }


def overview(
    session: Session, rows: list[tuple[Finding, Case | None, Asset | None, bool]],
) -> dict[str, dict[str, object]]:
    result: dict[str, dict[str, object]] = {}
    groups = _groups(session, {_group(item) for item, _, _, multiple in rows if multiple})
    receipts: dict[str, list[tuple[str, Finding, patch_history.Event]]] = defaultdict(list)
    for item, case, asset, multiple in rows:
        if not asset or not case or case.asset_id != asset.id or case.cve_id != item.cve_id:
            continue
        members = groups[_group(item)] if multiple else [item]
        fields = result[item.id] = {}
        if len(members) > LIMIT or len(members) != len({row.package_name for row in members}):
            fields["execution_issue"] = "同轮记录存在重复软件包或超过联合上限，请人工处理"
            continue
        if multiple:
            fields["batch_packages"] = [_summary(row, case) for row in members]
        if any(row.case_id != case.id or patch_execution.advice_issue(asset, row) for row in members):
            continue
        if case.status == "open" and not any(patch_history.latest_change(case, row) for row in members):
            fields["batch_finding_ids"] = [row.id for row in members]
        for row in members:
            event = receipt(asset, row, case)
            if event and event.get("batch_id") and not event.get("fleet_id"):
                receipts[str(event["batch_id"])].append((item.id, row, event))
    for receipt_id, items in receipts.items():
        members = [item for _, item, _ in items]
        signature = _members(members)
        if not 2 <= len(items) <= LIMIT or any(event.get("batch_members") != signature for _, _, event in items):
            continue
        if len({(row.asset_id, event.get("peer"), event.get("manager")) for _, row, event in items}) != 1:
            continue
        for key, _, _ in items:
            result[key].update(batch_rollback_id=receipt_id, batch_rollback_ids=sorted(row.id for row in members))
    return result
