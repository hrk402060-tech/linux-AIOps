"""Server-selected routes for interactive SSH. No client-supplied endpoints."""
from dataclasses import dataclass, field
from ipaddress import ip_address
import json
import logging
import os
from uuid import UUID

from fastapi import HTTPException
import paramiko
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.models.asset import Asset, AssetLifecycleStatus
from src.models.cmdb import CmdbChangeAudit
from src.models.credential import Credential, CredentialType
from src.models.ssh_host_key import SshHostKey
from src.services import asset_access
from src.services.crypto import CredentialVault
from src.services.ssh_connection import parse_private_key
from src.services.ssh_host_keys import host_key_from_record
from src.services.terminal_gateway import ParamikoShell


class Pin(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    host: str
    port: int = Field(ge=1, le=65535)
    fingerprint: str = Field(pattern=r"^SHA256:[A-Za-z0-9+/]{43}$")

    @field_validator("host")
    @classmethod
    def address(cls, host: str) -> str:
        ip = ip_address(host)
        if (str(ip) != host or "%" in host or ip.is_loopback or ip.is_multicast or
                ip.is_link_local or ip.is_unspecified or getattr(ip, "ipv4_mapped", None)):
            raise ValueError("需要固定的单播 IP")
        return host


class Jump(Pin):
    id: str = Field(pattern=r"^[0-9a-f-]{36}$")


class Route(Pin):
    jump: Jump | None = None
    directory: str | None = Field(
        default=None, pattern=r"^/srv/exchange/[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$",
    )

    @model_validator(mode="after")
    def check_path(self) -> "Route":
        if self.jump is None and self.directory is None:
            raise ValueError("需要跳板或传输目录")
        if self.jump and (self.jump.host == self.host or self.jump.fingerprint == self.fingerprint):
            raise ValueError("跳板与目标须分离")
        return self


@dataclass(frozen=True)
class Endpoint:
    asset: Asset
    credential: Credential
    secret: str = field(repr=False)
    key: paramiko.PKey


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("重复配置")
    return result


def route_for(target_id: str) -> Route | None:
    raw = os.environ.get("TERMINAL_MANAGED_TARGETS_JSON", "")
    if not raw:
        return None
    try:
        entries = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(entries, dict) or len(entries) > 128:
            raise ValueError("受管清单格式错误")
        routes = {uid: Route.model_validate(value) for uid, value in entries.items()}
        for uid, route in routes.items():
            if (str(UUID(uid)) != uid or (route.jump and (
                route.jump.id in routes or str(UUID(route.jump.id)) != route.jump.id
            ))):
                raise ValueError("受管目标编号或跳板冲突")
        return routes.get(target_id)
    except (ValueError, RecursionError) as error:
        raise ValueError("终端受管配置无效，请联系平台管理员") from error


def verify_endpoint(db: Session, principal: AuthPrincipal, uid: str, pin: Pin) -> tuple[Asset, paramiko.PKey]:
    if principal.auth_type != "session":
        raise HTTPException(status_code=403, detail="受管终端仅允许登录用户操作")
    asset_access.require_asset(db, principal, uid, ssh=True)
    asset = db.get(Asset, uid)
    record = db.scalar(select(SshHostKey).where(SshHostKey.asset_id == uid))
    if (
        not asset or asset.lifecycle_status != AssetLifecycleStatus.ENABLED or not asset.credential
        or (asset.host, asset.ssh_port) != (pin.host, pin.port)
        or not record or (record.host, record.port, record.fingerprint) != (pin.host, pin.port, pin.fingerprint)
    ):
        raise ValueError("受管终端的资产、地址或已登记主机指纹不匹配")
    return asset, host_key_from_record(record)


def verify_route(db: Session, principal: AuthPrincipal, target_id: str, route: Route) -> None:
    verify_endpoint(db, principal, target_id, route)
    if route.jump:
        verify_endpoint(db, principal, route.jump.id, route.jump)


def endpoint(
    db: Session, vault: CredentialVault, principal: AuthPrincipal, uid: str, pin: Pin,
) -> Endpoint:
    asset, key = verify_endpoint(db, principal, uid, pin)
    credential = asset.credential
    if credential is None:
        raise ValueError("未绑定凭据")
    secret = vault.decrypt(
        credential.encrypted_secret, credential.nonce, credential.id,
        credential.credential_type.value, credential.key_version,
    )
    return Endpoint(asset, credential, secret, key)


def _connect(endpoint: Endpoint, via: paramiko.SSHClient | None) -> paramiko.SSHClient:
    client = paramiko.SSHClient()
    host, port = endpoint.asset.host, endpoint.asset.ssh_port
    client.get_host_keys().add(
        host if port == 22 else f"[{host}]:{port}", endpoint.key.get_name(), endpoint.key,
    )
    client.set_missing_host_key_policy(paramiko.RejectPolicy())
    tunnel = None
    try:
        if via:
            transport = via.get_transport()
            if transport is None:
                raise paramiko.SSHException("跳板通道已关闭")
            tunnel = transport.open_channel("direct-tcpip", (host, port), ("127.0.0.1", 0), timeout=10)
        kind = endpoint.credential.credential_type
        client.connect(
            hostname=host, port=port, username=endpoint.credential.username,
            password=endpoint.secret if kind == CredentialType.PASSWORD else None,
            pkey=parse_private_key(endpoint.secret) if kind == CredentialType.PRIVATE_KEY else None,
            timeout=10, banner_timeout=10, auth_timeout=10, channel_timeout=10, sock=tunnel,
            look_for_keys=False, allow_agent=False,
        )
        return client
    except BaseException:
        client.close()
        if tunnel is not None:
            tunnel.close()
        raise


def open_managed(target: Endpoint, jump: Endpoint | None, columns: int, rows: int) -> ParamikoShell:
    via = client = None
    try:
        if jump:
            via = _connect(jump, None)
        client = _connect(target, via)
        channel = client.invoke_shell(term="xterm-256color", width=columns, height=rows)
        channel.settimeout(1.0)
        return ParamikoShell(client, channel, via)
    except BaseException:
        if client:
            client.close()
        if via:
            via.close()
        raise


def audit(
    db: Session, principal: AuthPrincipal, session_id: str, action: str, size: int = 0,
) -> None:
    db.add(CmdbChangeAudit(
        entity_type="terminal_operation", entity_id=session_id, action=action,
        operator_user_id=principal.user_id, operator_username=principal.username,
        trace_id=session_id, after_snapshot={"bytes": size},
    ))
    try:
        db.commit()
    except SQLAlchemyError as error:
        db.rollback()
        logging.getLogger(__name__).error("Terminal audit failed: %s", type(error).__name__)
        raise ValueError("终端操作审计保存失败，请先核对操作结果") from error
