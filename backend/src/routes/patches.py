from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.database import get_session
from src.auth import AuthPrincipal, authenticated_operator, require_admin, require_system_admin
from src.models.asset import Asset
from src.models.vulnerability import VulnerabilityCase, VulnerabilityFinding
from src.routes.patch_fleets import router as fleet_router
from src.services import vulnerabilities as vulnerability_service
from src.services.version_safety import compare_obvious_versions
from src.services import asset_access, patch_batch_targets, patch_batches, patch_execution, patch_history
from src.schemas.vulnerability import VulnerabilityDispositionUpdate

router = APIRouter(prefix="/patches", tags=["patches"])
router.include_router(fleet_router)


class PatchApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operator: str = Field(default="authenticated", min_length=2, max_length=120)
    confirmation: str = Field(min_length=2, max_length=120)
    reason: str = Field(min_length=2, max_length=1000)


class PatchRollbackRequest(PatchApprovalRequest):
    rollback_id: str = Field(pattern="^[0-9a-f]{32}$")


class BatchPreflight(BaseModel):
    model_config = ConfigDict(extra="forbid")
    finding_ids: list[Annotated[str, Field(min_length=1, max_length=36)]] = Field(
        min_length=2, max_length=patch_batch_targets.LIMIT,
    )
    rollback_id: str | None = Field(default=None, pattern="^[0-9a-f]{32}$")


class BatchExecution(BatchPreflight):
    plan_id: str = Field(pattern="^[0-9a-f]{32}$")
    reason: str = Field(min_length=2, max_length=1000)
    confirmation: str = Field(min_length=2, max_length=120)


@router.post("/batches/preflight")
def preflight_batch(
    payload: BatchPreflight, request: Request, principal: AuthPrincipal = Depends(require_system_admin),
    session: Session = Depends(get_session),
) -> dict[str, object]:
    return patch_batches.run(
        session, request.app.state.credential_vault, principal, payload.finding_ids, payload.rollback_id,
    )


@router.post("/batches/execute")
def execute_batch(
    payload: BatchExecution, request: Request, principal: AuthPrincipal = Depends(require_system_admin),
    session: Session = Depends(get_session),
) -> dict[str, object]:
    expected = "确认整批回退" if payload.rollback_id else "确认联合更新"
    if payload.confirmation.strip() != expected or len(payload.reason.strip()) < 2:
        raise HTTPException(400, f"请输入“{expected}”并填写变更原因")
    return patch_batches.run(
        session, request.app.state.credential_vault, principal, payload.finding_ids, payload.rollback_id,
        payload.plan_id, payload.reason.strip(),
    )


@router.get("")
def read_patch_advice(
    principal: AuthPrincipal = Depends(require_admin),
    session: Session = Depends(get_session),
) -> list[dict[str, object]]:
    visible_asset_ids = asset_access.visible_asset_ids(session, principal)
    group = (VulnerabilityFinding.asset_id, VulnerabilityFinding.cve_id, VulnerabilityFinding.scan_task_id)
    package = VulnerabilityFinding.package_name
    ranked = select(
        VulnerabilityFinding.id.label("finding_id"),
        func.row_number().over(
            partition_by=(VulnerabilityFinding.asset_id, VulnerabilityFinding.cve_id),
            order_by=(VulnerabilityFinding.detected_at.desc(), VulnerabilityFinding.id.desc()),
        ).label("position"),
        func.count().over(partition_by=(VulnerabilityFinding.asset_id, VulnerabilityFinding.cve_id)).label("total"),
        (func.min(package).over(partition_by=group) != func.max(package).over(partition_by=group)).label("multiple"),
    ).subquery()
    statement = select(VulnerabilityFinding, VulnerabilityCase, Asset, ranked.c.total, ranked.c.multiple).join(
        ranked, VulnerabilityFinding.id == ranked.c.finding_id,
    ).outerjoin(VulnerabilityCase, VulnerabilityCase.id == VulnerabilityFinding.case_id).outerjoin(
        Asset, Asset.id == VulnerabilityFinding.asset_id,
    ).where(ranked.c.position == 1)
    if visible_asset_ids is not None:
        statement = statement.where(VulnerabilityFinding.asset_id.in_(visible_asset_ids))
    findings = session.execute(statement.order_by(
        VulnerabilityFinding.detected_at.desc()
    ).limit(200)).all()
    batches = patch_batch_targets.overview(session, [
        (item, case, asset, multiple) for item, case, asset, _, multiple in findings
    ]) if principal.role == "admin" and principal.auth_type == "session" else {}
    return [{
        "id": item.id, "finding_id": item.id, "asset_id": item.asset_id,
        "asset_name": item.asset_name, "cve_id": item.cve_id,
        "package_name": item.package_name, "current_version": item.installed_version,
        "target_version": item.fixed_version, "severity": item.severity,
        "source_name": item.source_name, "vendor_url": item.vendor_url,
        "evidence_chain": item.evidence_chain,
        "status": _patch_status(case, item),
        "target_version_relation": compare_obvious_versions(
            item.installed_version, item.fixed_version
        ),
        "target_version_issue": patch_execution.MULTIPLE_PACKAGES if multiple else _target_version_issue(item),
        "rollback_plan": _rollback_plan(item),
        "approval_phrase": f"APPROVE {item.id}",
        **_execution_fields(case, principal, item, asset, multiple),
        **batches.get(item.id, {}),
        "history_count": count,
        "latest_scan_id": item.scan_task_id,
        "latest_scan_name": item.scan_task_name,
        "latest_detected_at": item.detected_at,
    } for item, case, asset, count, multiple in findings]


def _execution_fields(
    case: VulnerabilityCase | None, principal: AuthPrincipal, item: VulnerabilityFinding,
    asset: Asset | None, multiple: bool,
) -> dict[str, object]:
    fields: dict[str, object] = {"execution_enabled": False, "rollback_enabled": False}
    if case is None or case.asset_id != item.asset_id or case.cve_id != item.cve_id:
        return fields
    event = patch_history.latest_change(case, item)
    if event:
        fields.update(
            verified_version=event.get("verified_version"), package_arch=event.get("arch"),
            package_manager=event.get("manager"), change_status=event.get("status"),
        )
    if multiple or principal.role != "admin" or principal.auth_type != "session":
        return fields
    issue = patch_execution.advice_issue(asset, item)
    if case.status == "open":
        if event:
            issue = "变更后请重新扫描，再处理最新建议"
        fields.update(execution_enabled=issue is None, execution_issue=issue)
        if not issue and asset and asset.os_family in patch_history.APT_SYSTEMS:
            fields["package_manager"] = "apt"
    elif case.status == "pending_verification" and asset is not None and not issue:
        receipt = patch_history.rollback_receipt(asset, item, case)
        if receipt:
            fields.update(rollback_enabled=True, rollback_id=receipt.identifier)
    return fields


def _patch_status(case: VulnerabilityCase | None, finding: VulnerabilityFinding) -> str:
    disposition = case.status if case else "manual_confirmation"
    if disposition != "open":
        return str(disposition)
    relation = compare_obvious_versions(finding.installed_version, finding.fixed_version)
    if relation in {"lower_than_current", "equal_to_current"}:
        return "invalid_target"
    if relation == "unknown" or finding.conclusion != "confirmed":
        return "manual_confirmation"
    return "pending_approval"


def _target_version_issue(finding: VulnerabilityFinding) -> str | None:
    relation = compare_obvious_versions(finding.installed_version, finding.fixed_version)
    if relation == "lower_than_current":
        return "目标版本低于当前版本，禁止生成补丁建议"
    if relation == "equal_to_current":
        return "目标版本与当前版本相同，不能作为修复升级"
    if relation == "unknown":
        return "发行版版本无法安全比较，需人工核对厂商公告及 backport 修复"
    if finding.conclusion != "confirmed":
        return "漏洞判定需人工确认，请先核对厂商公告与版本证据"
    return None


def _rollback_plan(finding: VulnerabilityFinding) -> str:
    return (
        f"原版本 {finding.installed_version}。平台更新核实后，可在复扫前由管理员确认回退；"
        "缺少回执或原版本时需人工处理。"
    )


@router.post("/{finding_id}/approve")
def approve_patch_advice(
    finding_id: str, payload: PatchApprovalRequest, request: Request,
    principal: AuthPrincipal = Depends(require_admin),
    session: Session = Depends(get_session)
) -> dict[str, object]:
    finding = session.get(VulnerabilityFinding, finding_id)
    if finding is None:
        raise HTTPException(status_code=404, detail="补丁建议不存在")
    asset_access.require_asset(session, principal, finding.asset_id)
    expected = f"APPROVE {finding.id}"
    if payload.confirmation.strip() != expected:
        raise HTTPException(status_code=400, detail=f"确认文本必须为：{expected}")
    _, case = patch_execution.lock_target(session, finding)
    if case.status != "open" or patch_history.latest_change(case, finding):
        raise HTTPException(status_code=409, detail="当前漏洞状态不允许重复审批")
    issue = _target_version_issue(finding)
    if issue:
        detail = "目标版本低于当前版本，禁止审批补丁建议" if (
            compare_obvious_versions(finding.installed_version, finding.fixed_version) == "lower_than_current"
        ) else issue
        raise HTTPException(status_code=409, detail=detail)
    try:
        updated = vulnerability_service.update_disposition(
            session, finding, VulnerabilityDispositionUpdate(
                status="pending_verification", reason=payload.reason,
                operator=authenticated_operator(request),
            )
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return {**updated, "status": "pending_verification", "execution_enabled": False}


@router.post("/{finding_id}/execute")
def execute_patch_advice(
    finding_id: str, payload: PatchApprovalRequest, request: Request,
    principal: AuthPrincipal = Depends(require_system_admin),
    session: Session = Depends(get_session),
) -> dict[str, object]:
    return _request_change(session, principal, request, finding_id, payload)


@router.post("/{finding_id}/rollback")
def rollback_patch_advice(
    finding_id: str, payload: PatchRollbackRequest, request: Request,
    principal: AuthPrincipal = Depends(require_system_admin),
    session: Session = Depends(get_session),
) -> dict[str, object]:
    return _request_change(session, principal, request, finding_id, payload, payload.rollback_id)


def _request_change(
    session: Session, principal: AuthPrincipal, request: Request, finding_id: str,
    payload: PatchApprovalRequest, rollback_id: str | None = None,
) -> dict[str, object]:
    if principal.auth_type != "session":
        raise HTTPException(403, "请使用管理员账号登录后执行变更")
    expected = patch_execution.ROLLBACK_CONFIRMATION if rollback_id else patch_execution.CONFIRMATION
    if payload.confirmation.strip() != expected or len(payload.reason.strip()) < 2:
        raise HTTPException(400, f"请输入“{expected}”并填写变更原因")
    finding = session.get(VulnerabilityFinding, finding_id)
    if finding is None:
        raise HTTPException(404, "补丁建议不存在")
    asset_access.require_asset(session, principal, finding.asset_id, ssh=True)
    return patch_execution.execute(
        session, request.app.state.credential_vault, finding, principal.username, payload.reason.strip(), rollback_id,
    )
