from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

HistoryScope = Literal["cleanup_runs", "verification_runs"]


class DataResourceCount(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resource: str = Field(max_length=100)
    label: str = Field(max_length=100)
    count: int = Field(strict=True, ge=0)


class DataCleanupPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: HistoryScope | None = None
    retention_days: int = Field(strict=True, ge=1)
    cutoff_at: datetime
    counts: list[DataResourceCount] = Field(max_length=32)
    total: int = Field(strict=True, ge=0)
    expires_at: datetime
    confirmation_token: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_scope(self) -> "DataCleanupPreview":
        if self.scope is not None and not 30 <= self.retention_days <= 3650:
            raise ValueError("作业历史保留天数必须在 30 至 3650 天之间")
        return self


class DataJobCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["cleanup", "backup", "verify_backup"]
    confirmation: Literal["yes", "delete"]
    backup_job_id: UUID | None = None
    preview: DataCleanupPreview | None = None

    @model_validator(mode="after")
    def validate_operation(self) -> "DataJobCreate":
        expected = "delete" if self.kind == "cleanup" else "yes"
        if self.confirmation != expected:
            raise ValueError(f"请输入 {expected}")
        if (self.kind == "verify_backup") != (self.backup_job_id is not None):
            raise ValueError("恢复验证必须选择已完成的备份，其他操作不接受备份编号")
        if self.preview is not None and self.kind != "cleanup":
            raise ValueError("只有清理任务接受统计预览")
        return self


class DataJobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    kind: str
    status: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error_code: str | None
    result: dict[str, object] = Field(default_factory=dict)
