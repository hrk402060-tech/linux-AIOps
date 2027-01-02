"""Persist one immutable host selection and advance it only through reviewed waves."""
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.models.cmdb import CmdbChangeAudit
from src.models.platform_setting import PlatformSetting as Row
from src.schemas.execution_nodes import Alias
from src.services import patch_batch_targets as targets, patch_batches, patch_history, settings_repository

PREFIX = "patch.fleet."
ACTIVE = {"checking", "running"}
STALE = "多机计划已变化，请刷新后核对"
Group = Annotated[list[Annotated[str, Field(min_length=1, max_length=36)]], Field(min_length=1, max_length=12)]


def now() -> datetime:
    return datetime.now(timezone.utc)


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    groups: list[Group] = Field(min_length=2, max_length=12)
    size: int = Field(strict=True, ge=1, le=3)


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["preview", "execute", "rollback", "freeze"]
    pool: Alias | None = None
    version: int = Field(strict=True, ge=1)
    confirmation: str = Field(max_length=60, default="")
    reason: str = Field(max_length=1000, default="")


class Host(BaseModel):
    asset_id: str
    name: str
    ids: Group
    identity: str
    state: str = "pending"
    packages: list[dict[str, str]]
    receipt: str | None = None
    protected_plan: str = ""
    observed: dict[str, tuple[str, str]] = {}


class Fleet(BaseModel):
    id: str
    size: int
    owner: str
    hosts: list[Host]
    version: int = 0
    rollback: bool = False
    state: str = "pending"
    wave: list[int] = []
    current: int | None = None
    updated_at: datetime = Field(default_factory=now)
    expires_at: datetime | None = None
    reviewer: str | None = None
    issue: str = ""

    def next_wave(self) -> list[int]:
        indices = [i for i, h in enumerate(self.hosts) if h.state == ("applied" if self.rollback else "pending")]
        if self.rollback:
            indices.reverse()
        return [i for i in indices if i // self.size == indices[0] // self.size]

    def can_rollback(self) -> bool:
        return not self.rollback and self.state in {"pending", "ready", "blocked", "complete"} and any(
            host.state == "applied" for host in self.hosts
        )

    def stalled(self) -> bool:
        return self.state in ACTIVE and self.updated_at + timedelta(minutes=15) < now()

    def view(self, principal: AuthPrincipal, detail: bool = True) -> dict[str, object]:
        result = self.model_dump(mode="json", exclude={"reviewer", "hosts"})
        result.update(total_hosts=len(self.hosts), can_rollback=self.can_rollback(), stalled=self.stalled(),
                      mine=self.reviewer == principal.user_id)
        if detail:
            result["hosts"] = [host.model_dump(mode="json", exclude={"protected_plan", "identity", "ids", "receipt"})
                               for host in self.hosts]
        return result


def identity(batch: targets.Batch) -> str:
    asset = batch.asset
    return patch_batches._digest([
        asset.id, asset.name, asset.host, asset.ssh_port, asset.credential_id, asset.os_family.value,
        [[patch_history._identity(asset, f), f.scan_task_id, f.case_id, f.cve_id] for f in batch.findings],
    ])


def save(db: Session, fleet: Fleet, actor: AuthPrincipal, action: str, reason: str = "") -> None:
    previous = fleet.version
    fleet.version += 1
    fleet.updated_at = now()
    key = PREFIX + fleet.id
    if previous:
        row = settings_repository.record(db, key)
        if row is None or Fleet.model_validate_json(row.value).version != previous:
            raise HTTPException(409, STALE)
    else:
        row = Row(key=key)
        db.add(row)
    row.value, row.updated_at, row.updated_by = fleet.model_dump_json(), fleet.updated_at, actor.username
    db.add(CmdbChangeAudit(
        entity_type="patch_fleet", entity_id=fleet.id, action=action, trace_id=fleet.id,
        operator_user_id=actor.user_id, operator_username=actor.username,
        after_snapshot={"version": fleet.version, "state": fleet.state, "rollback": fleet.rollback,
                        "hosts": [h.asset_id for h in fleet.hosts], "wave": fleet.wave, "current": fleet.current,
                        "states": [h.state for h in fleet.hosts], "reason": reason},
    ))
    settings_repository.commit(db)


def fetch(db: Session, uid: str, *, write: bool = False) -> Fleet:
    key = PREFIX + uid
    if write and db.get_bind().dialect.name == "sqlite":
        settings_repository.lock(db)
    row = settings_repository.record(db, key) if write else db.get(Row, key, populate_existing=True)
    if not row:
        raise HTTPException(404, "找不到多机计划")
    return Fleet.model_validate_json(row.value)


def history(db: Session, actor: AuthPrincipal, offset: int, limit: int) -> dict[str, object]:
    scope = Row.key.startswith(PREFIX)
    rows = db.scalars(select(Row).where(scope).order_by(Row.updated_at.desc(), Row.key).limit(limit).offset(offset))
    return {"items": [Fleet.model_validate_json(row.value).view(actor, False) for row in rows],
            "total": db.scalar(select(func.count()).select_from(Row).where(scope))}


def create(db: Session, actor: AuthPrincipal, selection: Selection) -> Fleet:
    uid = str(selection.id)
    if db.get(Row, PREFIX + uid):
        raise HTTPException(409, "该计划已存在，请刷新历史")
    hosts: list[Host] = []
    addresses: set[tuple[str, int]] = set()
    for group in selection.groups:
        batch = targets.resolve(db, actor, group, None, fleet_id=uid)
        address = (batch.asset.host.lower(), batch.asset.ssh_port)
        if address in addresses:
            raise HTTPException(409, "同一主机只能参与一次")
        addresses.add(address)
        hosts.append(Host(
            asset_id=batch.asset.id, name=batch.asset.name, ids=group, identity=identity(batch),
            packages=[{"name": row.package_name, "before": row.installed_version, "after": row.fixed_version}
                      for row in batch.findings],
        ))
    fleet = Fleet(id=uid, owner=actor.username, size=selection.size, hosts=hosts)
    fleet.wave = fleet.next_wave()
    save(db, fleet, actor, "create")
    return fleet


def _begin(fleet: Fleet, actor: AuthPrincipal, command: Command) -> None:
    if command.action == "execute":
        if (fleet.state != "ready" or not fleet.expires_at or now() >= fleet.expires_at
                or actor.user_id != fleet.reviewer or fleet.wave != fleet.next_wave()):
            raise HTTPException(409, "预检人、有效期或批次不符，请重新预检")
        expected = "确认本批回退" if fleet.rollback else "确认本批更新"
        if command.confirmation != expected or len(command.reason) < 2:
            raise HTTPException(400, f"请输入“{expected}”和变更原因")
        fleet.state = "running"
        return
    if command.action == "rollback":
        if not fleet.can_rollback():
            raise HTTPException(409, "没有可反序回退的已核实主机")
        fleet.rollback = True
    elif fleet.state not in {"pending", "ready", "blocked"}:
        raise HTTPException(409, STALE)
    fleet.wave = fleet.next_wave()
    if not fleet.wave:
        raise HTTPException(409, STALE)
    for host in fleet.hosts:
        host.protected_plan = ""
    fleet.state, fleet.reviewer, fleet.expires_at = "checking", actor.user_id, None
    fleet.current, fleet.issue = None, ""


def claim(db: Session, actor: AuthPrincipal, uid: str, command: Command) -> Fleet:
    fleet = fetch(db, uid, write=True)
    if fleet.version != command.version:
        raise HTTPException(409, STALE)
    if command.action == "freeze":
        if not fleet.stalled() or command.confirmation != "冻结超时批次":
            raise HTTPException(409, "尚未超时或确认文本不符")
        if fleet.state == "running":
            fleet.state, fleet.issue = "uncertain", "执行中断，核对实际事务及版本并复扫，禁止重试"
            if fleet.current is not None:
                fleet.hosts[fleet.current].state = "uncertain"
        else:
            fleet.state, fleet.issue = "blocked", "预检中断，请重新预检"
    else:
        _begin(fleet, actor, command)
    save(db, fleet, actor, command.action, command.reason)
    return fleet
