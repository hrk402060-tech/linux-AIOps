"""Immutable endpoint approval bound to one registered service and health API."""
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.models.asset import Asset, AssetLifecycleStatus
from src.models.auth import User
from src.models.cmdb import CmdbServiceAsset, ServiceAssetStatus
from src.models.platform_setting import PlatformSetting
from src.models.probes import HttpProbe
from src.schemas.probes import Members, Vip
from src.services.probe_access import GROUP, ProbeAccessError
from src.services.probe_http import validate_targets

PREFIX = "http_probe.targets."


class Binding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    owner_id: str
    owner: str
    config: dict[str, str | int | None]
    members: dict[str, tuple[str, str]]
    targets: Members | Vip = Field(discriminator="kind")

    def info(self) -> dict[str, object]:
        count = len(self.members) if isinstance(self.targets, Members) else len(self.targets.addresses)
        return {"kind": self.targets.kind, "count": count}


def require_admin(actor: AuthPrincipal | None) -> str:
    if not actor or actor.auth_type != "session" or actor.role != "admin" or not actor.user_id:
        raise ProbeAccessError("多地址和负载均衡拨测需要管理员登录会话")
    return actor.user_id


def _binding(db: Session, probe: HttpProbe, spec: Members | Vip, owner_id: str, owner: str) -> Binding:
    if not probe.api_id:
        raise ValueError("多地址或负载均衡目标必须关联已登记的健康 API")
    principal = db.get(User, owner_id, populate_existing=True)
    if (not principal or not principal.enabled or principal.must_change_password or principal.role != "admin"
            or principal.username != owner):
        raise ProbeAccessError("目标批准人已失去管理员权限")
    ids = [probe.asset_id, *(spec.asset_ids if isinstance(spec, Members) else [])]
    rows = db.execute(select(Asset.id, Asset.host, CmdbServiceAsset.id).join(
        CmdbServiceAsset, CmdbServiceAsset.asset_id == Asset.id,
    ).where(Asset.id.in_(ids), Asset.lifecycle_status == AssetLifecycleStatus.ENABLED,
            CmdbServiceAsset.service_id == probe.service_id, CmdbServiceAsset.status == ServiceAssetStatus.ACTIVE))
    members = {key: (ip, relation) for key, ip, relation in rows}
    if len(members) != len(ids):
        raise ValueError("请选择同服务下已启用且互不重复的承载服务器")
    keys = ("id", "service_id", "api_id", "asset_id", "url", "method", "expected_status", "timeout_seconds")
    return Binding(owner_id=owner_id, owner=owner, config={k: getattr(probe, k) for k in keys},
                   members=members, targets=spec)


def _approved(binding: Binding, url: str, cidrs: str) -> list[str]:
    spec = binding.targets
    hosts = spec.addresses if isinstance(spec, Vip) else [ip for ip, _ in binding.members.values()]
    return sorted(validate_targets(url, hosts, cidrs))


def approve(
    db: Session, probe: HttpProbe, spec: Members | Vip, owner_id: str, allowed: str,
) -> None:
    probe.id = GROUP + uuid4().hex
    binding = _binding(db, probe, spec, owner_id, probe.operator_username)
    _approved(binding, probe.url, allowed)
    db.add(PlatformSetting(key=PREFIX + probe.id, value=binding.model_dump_json(), updated_by=binding.owner))


def approved(db: Session, probe: HttpProbe, allowed: str) -> list[str]:
    row = db.get(PlatformSetting, PREFIX + probe.id, populate_existing=True)
    if not row:
        raise ValueError("缺少目标审批，请停用后重新登记")
    original = Binding.model_validate_json(row.value)
    current = _binding(db, probe, original.targets, original.owner_id, original.owner)
    if current != original:
        raise ValueError("承载关系、目标或批准地址已发生变化，请重新登记")
    return _approved(current, probe.url, allowed)


def summaries(db: Session, ids: list[str]) -> dict[str, dict[str, object]]:
    keys = [PREFIX + uid for uid in ids if uid.startswith(GROUP)]
    if not keys:
        return {}
    rows = db.scalars(select(PlatformSetting).where(PlatformSetting.key.in_(keys)))
    return {row.key[len(PREFIX):]: Binding.model_validate_json(row.value).info() for row in rows}


Transport = Callable[[str, str, int, int, str], dict[str, object]]


def execute(
    probe: HttpProbe, approved_ips: list[str], transport: Transport, snapshot: dict[str, object],
) -> dict[str, object]:
    url, method, expected, timeout = probe.url, probe.method, probe.expected_status, probe.timeout_seconds

    def collect(address: str) -> dict[str, object]:
        try:
            return {"address": address, **transport(url, method, expected, timeout, address)}
        except ValueError:
            return {"address": address, "status": "error", "http_status": None,
                    "latency_ms": 0, "error_code": "capacity"}

    with ThreadPoolExecutor(max_workers=len(approved_ips), thread_name_prefix="probe-address") as pool:
        endpoints = list(pool.map(collect, approved_ips))
    snapshot["endpoints"] = endpoints
    codes = {item["http_status"] for item in endpoints}
    failed = [item for item in endpoints if item["status"] != "healthy"]
    state = "error" if any(item["status"] == "error" for item in failed) else "unhealthy" if failed else "healthy"
    return {
        "status": state, "http_status": endpoints[0]["http_status"] if len(codes) == 1 else None,
        "latency_ms": max(int(str(item["latency_ms"])) for item in endpoints),
        "error_code": ("endpoint_failed" if len(endpoints) > 1 else failed[0]["error_code"]) if failed else None,
    }
