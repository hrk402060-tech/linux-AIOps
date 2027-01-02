"""One versioned, opt-in schedule per probe. Only its display fields leave the server."""
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from src.models.platform_setting import PlatformSetting
from src.models.probes import HttpProbe

PREFIX = "http_probe.plan."
Minutes = Annotated[int, Field(ge=1, le=1440, strict=True)]


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=0, strict=True)
    interval_minutes: Minutes | None


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    owner_id: str
    owner: str
    address: str
    version: int
    interval_minutes: Minutes | None
    next_at: AwareDatetime | None
    last_status: Literal["pending", "running", "healthy", "unhealthy", "error", "blocked", "off"]
    last_at: AwareDatetime | None = None

    def public(self) -> dict[str, object]:
        return self.model_dump(mode="json", exclude={"owner", "owner_id", "address"})


class Conflict(ValueError):
    """A new configuration superseded the version under review."""


def lock_probe(db: Session, uid: str) -> HttpProbe:
    if db.get_bind().dialect.name == "sqlite":
        db.execute(update(HttpProbe).where(HttpProbe.id == uid).values(status=HttpProbe.status))
    probe = db.get(HttpProbe, uid, with_for_update=True, populate_existing=True)
    if probe is None:
        raise LookupError("Probe not found")
    return probe


def summaries(db: Session, ids: list[str]) -> dict[str, dict[str, object]]:
    if not ids:
        return {}
    rows = db.scalars(select(PlatformSetting).where(PlatformSetting.key.in_([PREFIX + uid for uid in ids])))
    return {row.key[len(PREFIX):]: Plan.model_validate_json(row.value).public() for row in rows}


def save(
    db: Session, uid: str, form: Edit, owner_id: str, owner: str, address: str,
) -> Plan:
    row = db.get(PlatformSetting, PREFIX + uid, populate_existing=True)
    version = Plan.model_validate_json(row.value).version if row else 0
    if version != form.expected_version:
        raise Conflict("定时计划已变更，请刷新后重新核对")
    interval = form.interval_minutes
    plan = Plan(
        owner_id=owner_id, owner=owner, address=address, interval_minutes=interval, version=version + 1,
        next_at=datetime.now(timezone.utc) + timedelta(minutes=interval) if interval else None,
        last_status="pending" if interval else "off",
    )
    if row is None:
        row = PlatformSetting(key=PREFIX + uid)
        db.add(row)
    row.value, row.updated_by = plan.model_dump_json(), owner
    return plan


def deactivate(db: Session, uid: str, operator: str) -> None:
    row = db.get(PlatformSetting, PREFIX + uid, populate_existing=True)
    if not row:
        return
    plan = Plan.model_validate_json(row.value)
    if plan.interval_minutes is not None:
        plan.version += 1
        plan.interval_minutes, plan.next_at, plan.last_status = None, None, "off"
        row.value, row.updated_by = plan.model_dump_json(), operator
