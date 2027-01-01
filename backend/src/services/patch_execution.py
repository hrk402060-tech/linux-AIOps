from datetime import datetime, timezone
import logging

from cryptography.exceptions import InvalidTag
import paramiko
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from src.models.asset import Asset, AssetLifecycleStatus, OsFamily
from src.models.vulnerability import VulnerabilityCase, VulnerabilityFinding
from src.schemas.vulnerability import VulnerabilityDispositionUpdate
from src.services import apt_patch, patch_history, rpm_patch, vulnerabilities
from src.services.crypto import CredentialVault
from src.services.ssh_connection import open_client
from src.services.version_safety import compare_obvious_versions

CONFIRMATION = "确认更新软件包"
ROLLBACK_CONFIRMATION = "确认回退软件包"
MULTIPLE_PACKAGES = "同一轮记录涉及多个软件包，请人工逐项核对后复扫"
_RPM_SYSTEMS = {
    OsFamily.AUTO, OsFamily.OPENEULER, OsFamily.RHEL, OsFamily.CENTOS,
    OsFamily.ROCKY, OsFamily.ALMALINUX, OsFamily.ANOLIS, OsFamily.KYLIN, OsFamily.UOS,
}
_log = logging.getLogger(__name__)


def availability_issue(asset: Asset | None) -> str | None:
    if asset is None or asset.lifecycle_status != AssetLifecycleStatus.ENABLED:
        return "仅可更新已启用的服务器"
    if asset.os_family not in _RPM_SYSTEMS | patch_history.APT_SYSTEMS:
        return "仅支持 YUM/DNF 系统及已标明 Debian、Ubuntu 的 APT 系统"
    if asset.credential_id is None:
        return "请先在服务器资产中配置 SSH 登录"
    return None


def advice_issue(asset: Asset | None, finding: VulnerabilityFinding) -> str | None:
    issue = availability_issue(asset)
    if issue or not asset:
        return issue
    use_apt = asset.os_family in patch_history.APT_SYSTEMS
    eligible = apt_patch.is_apt_advice(finding) if use_apt else rpm_patch.is_rpm_advice(finding)
    if not eligible or not finding.advisory_id.strip() or not (finding.knowledge_version or "").strip():
        return "缺少已确认、高置信度且版本完整的修复公告"
    if compare_obvious_versions(finding.installed_version, finding.fixed_version) in {
        "lower_than_current", "equal_to_current",
    }:
        return "修复版本必须高于原版本"
    return None


def execute(
    session: Session, vault: CredentialVault, finding: VulnerabilityFinding, operator: str, reason: str,
    rollback_id: str | None = None,
) -> dict[str, object]:
    asset, case = lock_target(session, finding)
    issue = advice_issue(asset, finding)
    if issue or asset is None:
        raise HTTPException(409, issue or "服务器不存在")
    receipt = None
    if rollback_id is not None:
        receipt = patch_history.rollback_receipt(asset, finding, case)
        if not receipt or receipt.identifier != rollback_id:
            raise HTTPException(409, "没有匹配的已核实更新回执，请刷新后核对")
    elif case.status != "open" or patch_history.latest_change(case, finding):
        raise HTTPException(409, "补丁建议已变化，请复扫后选择最新待处理建议")
    evidence: patch_history.Event = {}
    outcome, detail = _apply(vault, asset, finding, receipt, evidence)
    action = {"applied": "rolled_back", "blocked": "rollback_blocked", "uncertain": "rollback_uncertain"}
    status = action[outcome] if receipt else outcome
    case.audit_history = [*case.audit_history, {
        "status": f"patch_{status}", "operator": operator, "reason": f"{reason}；{detail}",
        "occurred_at": datetime.now(timezone.utc).isoformat(), "verification_scan_id": None,
        "finding_id": finding.id, "package": finding.package_name, "target_version": finding.fixed_version,
        "rollback_of": rollback_id, **evidence,
    }]
    if outcome == "blocked":
        session.commit()
        raise HTTPException(409, detail)
    disposition = "open" if status == "rolled_back" else "pending_verification"
    result = vulnerabilities.update_disposition(session, finding, VulnerabilityDispositionUpdate(
        status=disposition, operator=operator, reason=f"{detail}；请重新扫描验证",
    ))
    if outcome == "uncertain":
        raise HTTPException(409, detail)
    return {**result, "status": disposition, "execution_enabled": False}


def lock_target(session: Session, finding: VulnerabilityFinding) -> tuple[Asset | None, VulnerabilityCase]:
    try:
        asset = session.get(Asset, finding.asset_id, with_for_update={"nowait": True}, populate_existing=True)
        case = session.get(VulnerabilityCase, finding.case_id, with_for_update={"nowait": True}, populate_existing=True) if finding.case_id else None
    except OperationalError as error:
        _log.warning("Could not lock patch target %s (%s)", finding.id, type(error).__name__)
        raise HTTPException(409, "服务器或漏洞记录正在处理，请刷新后再试") from error
    latest = session.scalar(select(VulnerabilityFinding.id).where(
        VulnerabilityFinding.asset_id == finding.asset_id, VulnerabilityFinding.cve_id == finding.cve_id,
    ).order_by(VulnerabilityFinding.detected_at.desc(), VulnerabilityFinding.id.desc()).limit(1))
    if case is None or case.asset_id != finding.asset_id or case.cve_id != finding.cve_id or latest != finding.id:
        raise HTTPException(409, "补丁建议已变化，请刷新后选择最新待处理建议")
    other = session.scalar(select(VulnerabilityFinding.id).where(
        VulnerabilityFinding.asset_id == finding.asset_id, VulnerabilityFinding.cve_id == finding.cve_id,
        VulnerabilityFinding.scan_task_id == finding.scan_task_id,
        VulnerabilityFinding.package_name != finding.package_name,
    ).limit(1))
    if other is not None:
        raise HTTPException(409, MULTIPLE_PACKAGES)
    return asset, case


def _apply(
    vault: CredentialVault, asset: Asset, finding: VulnerabilityFinding,
    receipt: patch_history.Receipt | None, evidence: patch_history.Event,
) -> tuple[str, str]:
    credential = asset.credential
    if credential is None:
        return "blocked", "请先在服务器资产中配置 SSH 登录"
    try:
        secret = vault.decrypt(
            credential.encrypted_secret, credential.nonce, credential.id,
            credential.credential_type.value, credential.key_version,
        )
        with open_client(asset, credential, secret) as client:
            transport = client.get_transport()
            peer = transport.get_remote_server_key().fingerprint if transport else None
            if not peer or (receipt and peer != receipt.peer):
                return "blocked", "无法确认同一 SSH 主机身份，已阻止变更"
            module = apt_patch if asset.os_family in patch_history.APT_SYSTEMS else rpm_patch
            if receipt:
                change = module.rollback_package(client, receipt.change)
            else:
                change = module.update_package(client, finding.package_name, finding.installed_version, finding.fixed_version)
            evidence.update(patch_history.verified_event(asset, finding, change, peer))
    except rpm_patch.PatchUpdateError as error:
        return ("uncertain" if error.verify_required else "blocked"), str(error)
    except paramiko.BadHostKeyException:
        return "blocked", "SSH 主机身份已变化，已阻止变更"
    except (EOFError, OSError, paramiko.SSHException, ValueError, InvalidTag) as error:
        _log.warning("Patch preflight failed for %s (%s)", finding.id, type(error).__name__)
        if evidence:
            return "uncertain", "连接关闭时发生异常，请核对软件包事务并复扫"
        return "blocked", "无法验证 SSH 主机身份、登录或读取软件包信息，未开始变更"
    return "applied", "已回退并核实原版本" if receipt else "已更新并核实公告目标版本"
