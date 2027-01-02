"""Wire contract for standalone, pull-based Linux task runners."""
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Alias = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$")]
Kind = Literal["host", "service", "archive", "business", "batch"]
Error = Literal["not_configured", "unavailable", "timeout", "changed", "execution_failed"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Register(Strict):
    name: Alias
    pool: Alias


class Dispatch(Strict):
    id: UUID
    kind: Kind
    pool: Alias
    node_id: UUID | None = None
    alias: Alias | None = None

    @model_validator(mode="after")
    def target(self) -> Self:
        if (self.alias is None) != (self.kind == "host"):
            raise ValueError("服务和归档任务必须指定目标别名，主机任务无需别名")
        return self


class AgentPoll(Strict):
    services: list[Alias] = Field(default_factory=list, max_length=32)
    archives: list[Alias] = Field(default_factory=list, max_length=32)
    businesses: list[Alias] = Field(default_factory=list, max_length=32)
    batches: list[Alias] = Field(default_factory=list, max_length=32)


class Node(Register):
    id: UUID
    enabled: bool
    last_seen: datetime | None = None
    capabilities: AgentPoll = Field(default_factory=AgentPoll)
    token_hash: str


class HostResult(Strict):
    memory_percent: float = Field(ge=0, le=100, strict=True)
    disk_percent: float = Field(ge=0, le=100, strict=True)
    load_1m: float = Field(ge=0, le=1_000_000, strict=True)


class ServiceResult(Strict):
    state: Literal["active", "inactive", "failed", "activating", "deactivating", "reloading", "maintenance"]


class ArchiveResult(Strict):
    verified: bool = Field(strict=True)
    bytes: int = Field(ge=0, le=2**53 - 1, strict=True)


class BusinessResult(Strict):
    http_status: int = Field(strict=True, ge=100, le=599)
    latency_ms: int = Field(strict=True, ge=0, le=900000)


class BatchResult(Strict):
    batch_state: Literal["ok", "failed", "stale"]
    age_seconds: int = Field(strict=True, ge=0, le=2**53 - 1)


Result = HostResult | ServiceResult | ArchiveResult | BusinessResult | BatchResult


class Lease(Strict):
    id: UUID
    lease: str = Field(pattern=r"^[a-zA-Z0-9_-]{43}$")


class Complete(Lease):
    result: Result | None = None
    error: Error | None = None

    @model_validator(mode="after")
    def exclusive(self) -> Self:
        if (self.result is None) == (self.error is None):
            raise ValueError("必须指定一种结果")
        return self


class Job(Dispatch):
    state: Literal["queued", "running", "succeeded", "failed", "cancelled"] = "queued"
    owner: str
    owner_id: str
    created_at: datetime
    attempt: int = 0
    runner: UUID | None = None
    lease_hash: str | None = None
    deadline: datetime | None = None
    completed_at: datetime | None = None
    result: Result | None = None
    error: str | None = None
