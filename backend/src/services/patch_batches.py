from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import time
from uuid import uuid4

from cryptography.exceptions import InvalidTag
from fastapi import HTTPException
import paramiko
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.services import patch_batch_targets as targets, patch_execution, patch_history, patch_transaction, vulnerabilities
from src.services.crypto import CredentialVault
from src.services.patch_batch_targets import Batch
from src.services.rpm_patch import PackageChange, PatchUpdateError

_log = logging.getLogger(__name__)
_REMOTE_ERRORS = (EOFError, OSError, paramiko.SSHException, ValueError, InvalidTag)
_UNCERTAIN = "整批结果未核实，请核对每个包的版本、事务和服务后复扫，禁止直接重试"
_STALE = "预检已过期或变更清单不符，请重新预检"
Guard = Callable[[Batch], None]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _fingerprint(batch: Batch, identity: AuthPrincipal, peer: str, changes: list[PackageChange]) -> str:
    asset = batch.asset
    return _digest([
        identity.user_id, identity.username, asset.id, asset.host, asset.ssh_port, asset.credential_id,
        asset.os_family.value, peer, batch.rollback_id, [asdict(row) for row in changes],
        [[patch_history._identity(asset, row), row.cve_id, row.scan_task_id, row.case_id] for row in batch.findings],
    ])


def _record_plan(
    batch: Batch, principal: AuthPrincipal, peer: str, changes: list[PackageChange],
) -> dict[str, object]:
    token = uuid4().hex
    expires = (_now() + timedelta(minutes=5)).isoformat()
    event = {
        "status": "patch_batch_preflight", "operator": principal.username, "occurred_at": _now().isoformat(),
        "reason": f"{'整批回退' if batch.rollback_id else '联合更新'}预检通过，共 {len(changes)} 个包",
        "plan_digest": _digest(token), "expires_at": expires, "batch_members": batch.ids,
        "fingerprint": _fingerprint(batch, principal, peer, changes), "rollback_of": batch.rollback_id,
        "fleet_id": batch.fleet_id,
    }
    for case in batch.cases.values():
        case.audit_history = [*case.audit_history, event]
    return {"plan_id": token, "expires_at": expires, "packages": [asdict(change) for change in changes]}


def _check_plan(batch: Batch, principal: AuthPrincipal, plan_id: str, fingerprint: str | None = None) -> None:
    for case in batch.cases.values():
        event = case.audit_history[-1] if case.audit_history else {}
        if (
            event.get("status") != "patch_batch_preflight" or event.get("operator") != principal.username
            or event.get("plan_digest") != _digest(plan_id) or event.get("batch_members") != batch.ids
            or event.get("rollback_of") != batch.rollback_id or (event.get("expires_at") or "") <= _now().isoformat()
            or event.get("fleet_id") != batch.fleet_id or (fingerprint and fingerprint != event.get("fingerprint"))
        ):
            raise HTTPException(409, _STALE)


def _validate_restore(batch: Batch, peer: str, changes: list[PackageChange]) -> None:
    for item, change in zip(batch.findings, changes, strict=True):
        event = targets.receipt(batch.asset, item, batch.cases[str(item.case_id)])
        expected = {
            "peer": peer, "manager": change.manager, "arch": change.arch,
            "verified_version": change.before, "before": change.after, "package": change.name,
        }
        if not event or any(event.get(key) != value for key, value in expected.items()):
            raise PatchUpdateError("主机、架构、管理器或当前版本与联合更新回执不符，已阻止整批回退")


def _readback(
    client: paramiko.SSHClient, changes: list[PackageChange], rollback: bool, deadline: float,
) -> tuple[bool, dict[str, tuple[str, str]]]:
    try:
        success = patch_transaction.dispatch(client, changes, rollback, deadline) == 0
    except _REMOTE_ERRORS as error:
        _log.warning("Batch dispatch unconfirmed (%s)", type(error).__name__)
        success = False
    observed: dict[str, tuple[str, str]] = {}
    for change in changes:
        try:
            observed[change.name] = patch_transaction.read_version(client, change, deadline)
        except _REMOTE_ERRORS as error:
            _log.warning("Batch verification failed for %s (%s)", change.name, type(error).__name__)
        if observed.get(change.name) != (change.after, change.arch):
            success = False
    return success, observed


def _record(
    batch: Batch, operator: str, reason: str, identifier: str, peer: str, changes: list[PackageChange],
    success: bool = False, observed: dict[str, tuple[str, str]] | None = None,
) -> None:
    rollback = bool(batch.rollback_id)
    status = ("patch_rolled_back" if rollback else "patch_applied") if success else (
        "patch_rollback_uncertain" if rollback else "patch_uncertain"
    )
    detail = ("整批已回退，请检查服务后复扫" if rollback else "联合更新已核实，请检查服务后复扫") if success else _UNCERTAIN
    if observed is None:
        detail = "整批变更待核实，如执行中断请核对事务后复扫"
    for item, change in zip(batch.findings, changes, strict=True):
        case = batch.cases[str(item.case_id)]
        version, arch = (observed or {}).get(item.package_name, (None, None))
        readback = f"回读 {version} · {arch}" if version else "尚未核实"
        event = {
            **patch_history._identity(batch.asset, item), "peer": peer, "manager": change.manager,
            "arch": change.arch, "before": change.before, "verified_version": version if success else None,
            "observed_version": version, "observed_arch": arch, "batch_id": identifier,
            "batch_members": batch.ids, "rollback_of": batch.rollback_id, "status": status,
            "operator": operator, "occurred_at": _now().isoformat(),
            "reason": f"{reason}；{change.name} {change.before} → {change.after}，{readback}；{detail}",
            "phase": "reserved" if observed is None else "result",
            "fleet_id": batch.fleet_id,
        }
        case.audit_history = [*case.audit_history, event]
    for case in batch.cases.values():
        disposition = "open" if success and rollback else "pending_verification"
        vulnerabilities._set_case(case, disposition, detail, operator, None)
        if observed is None:
            case.audit_history[-1]["reservation"] = identifier


def _execute(
    session: Session, batch: Batch, principal: AuthPrincipal, client: paramiko.SSHClient, peer: str,
    changes: list[PackageChange], deadline: float, reason: str, guard: Guard | None,
) -> dict[str, object]:
    ids = [item.id for item in batch.findings]
    identifier = uuid4().hex
    fingerprint = _fingerprint(batch, principal, peer, changes)
    # Persist an uncertain result before SSH dispatch so a lost worker cannot reopen the same operation.
    _record(batch, principal.username, reason, identifier, peer, changes)
    session.commit()
    session.expire_all()
    locked = targets.resolve(session, principal, ids, batch.rollback_id, reserved=identifier, fleet_id=batch.fleet_id)
    if fingerprint != _fingerprint(locked, principal, peer, changes):
        raise HTTPException(409, _UNCERTAIN)
    if guard:
        guard(locked)
    success, observed = _readback(client, changes, bool(batch.rollback_id), deadline)
    _record(locked, principal.username, reason, identifier, peer, changes, success, observed)
    session.commit()
    if not success:
        raise HTTPException(409, _UNCERTAIN)
    if batch.fleet_id:
        return {"receipt": identifier, "observed": observed}
    return {"status": "open" if batch.rollback_id else "pending_verification", "packages": len(changes)}


def _block(session: Session, batch: Batch, principal: AuthPrincipal, detail: str, reason: str) -> None:
    event = {
        "status": "patch_rollback_blocked" if batch.rollback_id else "patch_batch_blocked",
        "operator": principal.username, "reason": f"{reason}；{detail}" if reason else detail,
        "occurred_at": _now().isoformat(), "batch_members": batch.ids, "rollback_of": batch.rollback_id,
    }
    for case in batch.cases.values():
        case.audit_history = [*case.audit_history, event]
    session.commit()


def _process(
    session: Session, batch: Batch, principal: AuthPrincipal, vault: CredentialVault, plan_id: str | None, reason: str,
    guard: Guard | None,
) -> dict[str, object]:
    if plan_id:
        _check_plan(batch, principal, plan_id)
    started = False
    try:
        credential = batch.asset.credential
        if not credential:
            raise PatchUpdateError("请先配置服务器 SSH 登录")
        secret = vault.decrypt(
            credential.encrypted_secret, credential.nonce, credential.id,
            credential.credential_type.value, credential.key_version,
        )
        with patch_execution.open_client(batch.asset, credential, secret) as client:
            transport = client.get_transport()
            peer = transport.get_remote_server_key().fingerprint if transport else None
            if not peer:
                raise PatchUpdateError("无法识别 SSH 主机身份")
            deadline = time.monotonic() + 85
            changes = patch_transaction.preview(
                client, batch.findings, bool(batch.rollback_id), deadline,
                apt=batch.asset.os_family in patch_history.APT_SYSTEMS,
            )
            if batch.rollback_id:
                _validate_restore(batch, peer, changes)
            if plan_id:
                _check_plan(batch, principal, plan_id, _fingerprint(batch, principal, peer, changes))
                started = True
                return _execute(session, batch, principal, client, peer, changes, deadline, reason, guard)
            result = _record_plan(batch, principal, peer, changes)
        session.commit()
        return result
    except _REMOTE_ERRORS as error:
        _log.warning("Patch batch failed on %s (%s)", batch.asset.id, type(error).__name__)
        if started:
            raise HTTPException(409, _UNCERTAIN) from error
        detail = str(error) if isinstance(error, PatchUpdateError) else "SSH 登录或联合预检失败，未开始变更"
        _block(session, batch, principal, detail, reason)
        raise HTTPException(409, detail) from error


def run(
    session: Session, vault: CredentialVault, principal: AuthPrincipal, ids: list[str], rollback_id: str | None,
    plan_id: str | None = None, reason: str = "", *, fleet_id: str | None = None, guard: Guard | None = None,
) -> dict[str, object]:
    if principal.auth_type != "session" or principal.role != "admin":
        raise HTTPException(403, "请使用管理员账号登录后执行变更")
    try:
        batch = targets.resolve(session, principal, ids, rollback_id, fleet_id=fleet_id)
        if guard:
            guard(batch)
        return _process(session, batch, principal, vault, plan_id, reason, guard)
    except SQLAlchemyError as error:
        session.rollback()
        _log.error("Could not persist package batch (%s)", type(error).__name__)
        raise HTTPException(503, _UNCERTAIN if plan_id else "预检记录写入失败，未开始变更") from error
