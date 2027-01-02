from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Members(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["members"]
    asset_ids: list[Annotated[str, Field(min_length=1, max_length=36)]] = Field(min_length=1, max_length=3)


class Vip(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["vip"]
    addresses: list[Annotated[str, Field(min_length=2, max_length=45)]] = Field(min_length=1, max_length=4)
    approved: bool = Field(strict=True)

    @field_validator("approved")
    @classmethod
    def approval(cls, value: bool) -> bool:
        if not value:
            raise ValueError("请先批准负载均衡地址")
        return value


class ProbeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    service_id: str = Field(min_length=1, max_length=36)
    api_id: str | None = Field(default=None, max_length=36)
    asset_id: str = Field(min_length=1, max_length=36)
    url: str = Field(min_length=1, max_length=1000)
    method: Literal["GET", "HEAD"] = "HEAD"
    expected_status: int = Field(default=200, ge=200, le=599)
    timeout_seconds: int = Field(default=5, ge=1, le=5)
    targets: Members | Vip | None = Field(default=None, discriminator="kind")


class ProbeStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["active", "disabled"]
