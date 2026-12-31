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


class HelmTarget(ActionPlan):
    release: Annotated[Name, Field(max_length=53)]
    repository: Name
    repository_uid: UID
    chart_digest: Digest
    chart_version: Version

    @model_validator(mode="after")
    def local_target(self) -> Self:
        if self.endpoint != self.cluster_endpoint or self.namespace.startswith("kube-") or (
            self.namespace in {"default", "flux-system"}
        ):
            raise ValueError("仅允许已登记集群的独立工作负载命名空间")
        return self


class HelmAdoptionPlan(HelmTarget):
    action: Literal["helm_adopt"]
    management_identity: Name
    namespace_uid: UID
    release_uid: UID
    generation: int = Field(gt=0, lt=2**63 - 1)
    revision: int = Field(gt=0, lt=2**63 - 1)
    spec_digest: Digest
    repository_generation: int = Field(gt=0, lt=2**63)
    repository_spec_digest: Digest
    marker: UID | None

    @model_validator(mode="after")
    def separate_roles(self) -> Self:
        if self.identity == self.management_identity:
            raise ValueError("纳管必须使用独立只读身份")
        return self

    def summary(self) -> str:
        return (f"只读核验 {self.namespace}/{self.release}，命名空间 UID {self.namespace_uid}，"
                f"发布 UID {self.release_uid}，代次 {self.generation}，修订 {self.revision}，"
                f"原标记 {self.marker or '不存在'}，规格 {self.spec_digest}。"
                f"来源 {self.repository} ({self.repository_uid})，代次 {self.repository_generation}，"
                f"来源规格 {self.repository_spec_digest}，Chart {self.chart_version}，{self.chart_digest}。"
                f"核验身份 {self.identity}，后续变更身份 {self.management_identity}；只登记当前版本。")


class HelmPlan(HelmTarget):
    action: Literal["helm"]
    mode: Literal["install", "upgrade", "rollback"] = "install"
    current: CurrentRelease | None = None
    rollback_operation_id: UID | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def validate_transition(self) -> Self:
        if (self.mode == "install") != (self.current is None):
            raise ValueError("仅升级和回退必须绑定已核验的当前发布")
        old = self.current
        if "rollback_operation_id" in self.model_fields_set and (
            self.mode != "rollback" or not old or not self.rollback_operation_id
            or self.rollback_operation_id == old.operation_id
        ):
            raise ValueError("仅回退方案可指定不同于当前工单的历史工单编号")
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
        target = ""
        if self.rollback_operation_id:
            verb = "回退至指定已核验版本"
            target = f"目标工单 {self.rollback_operation_id}。"
        return (f"{verb} {self.namespace}/{self.release}，UID {old.release_uid}，"
                f"代次 {old.generation}，修订 {old.revision}，前序工单 {old.operation_id}。"
                f"原来源 {old.repository} ({old.repository_uid})，{old.chart_version}，{old.chart_digest}；"
                f"目标来源 {self.repository} ({self.repository_uid})，{self.chart_version}，{self.chart_digest}。{target}")
