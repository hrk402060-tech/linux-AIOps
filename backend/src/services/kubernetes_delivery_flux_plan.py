"""Operator-authored, immutable Flux targets. User requests contain only a profile ID."""
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.services.kubernetes_delivery_types import ActionPlan, Name

UID_PATTERN = r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$"
UID = Annotated[str, Field(pattern=UID_PATTERN)]
Digest = Annotated[str, Field(pattern=r"^sha256:[a-f0-9]{64}$")]
Version = Annotated[str, Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+(-[a-zA-Z0-9.-]+)?$", max_length=64)]


class CurrentRelease(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, str_strip_whitespace=True)
    operation_id: UID
    release_uid: UID
    generation: int = Field(gt=0, lt=2**63 - 1)
    revision: int = Field(gt=0, lt=2**63 - 1)
    repository: Name
    repository_uid: UID
    chart_digest: Digest
    chart_version: Version


class HelmPlan(ActionPlan):
    action: Literal["helm"]
    release: Annotated[Name, Field(max_length=53)]
    repository: Name
    repository_uid: UID
    chart_digest: Digest
    chart_version: Version
    mode: Literal["install", "upgrade", "rollback"] = "install"
    current: CurrentRelease | None = None

    @model_validator(mode="after")
    def local_target(self) -> Self:
        if self.endpoint != self.cluster_endpoint or self.namespace.startswith("kube-") or (
            self.namespace in {"default", "flux-system"}
        ):
            raise ValueError("仅允许已登记集群的独立工作负载命名空间")
        if (self.mode == "install") != (self.current is None):
            raise ValueError("仅升级和回退必须绑定已核验的当前发布")
        old = self.current
        if not old:
            return self
        if (self.repository == old.repository or self.repository_uid == old.repository_uid
                or self.chart_digest == old.chart_digest):
            raise ValueError("变更必须引用另一份独立且摘要不同的固定来源")
        if self.mode == "upgrade":
            if "-" in old.chart_version or "-" in self.chart_version:
                raise ValueError("仅允许升级正式版本")
            if tuple(map(int, self.chart_version.split("."))) <= tuple(map(int, old.chart_version.split("."))):
                raise ValueError("升级必须指向更高版本")
        return self

    def summary(self) -> str:
        old = self.current
        if old is None:
            return (f"安装 {self.namespace}/{self.release}，来源 {self.repository}，"
                    f"版本 {self.chart_version}，{self.chart_digest}；不替换已有发布。")
        verb = "升级" if self.mode == "upgrade" else "回退至上一已核验版本"
        return (f"{verb} {self.namespace}/{self.release}，UID {old.release_uid}，"
                f"代次 {old.generation}，修订 {old.revision}，前序工单 {old.operation_id}。"
                f"原来源 {old.repository} ({old.repository_uid})，{old.chart_version}，{old.chart_digest}；"
                f"目标来源 {self.repository} ({self.repository_uid})，{self.chart_version}，{self.chart_digest}。")
