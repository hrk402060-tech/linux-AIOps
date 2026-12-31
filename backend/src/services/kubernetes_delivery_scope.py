"""Explicit namespace sets for an approved backup or isolated restore."""
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, model_serializer, model_validator

from src.services.kubernetes_delivery_types import ActionPlan, Name, Object

Uid = Annotated[str, Field(pattern=r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$")]
Volumes = Annotated[int, Field(ge=0, le=256)]


class Namespace(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    source: Name
    volumes: Volumes


class BackupNamespace(Namespace):
    source_uid: Uid


class RestoreNamespace(Namespace):
    target: Name


class StoragePlan(ActionPlan):
    storage: Name
    storage_uid: Uid
    expected_volumes: Volumes
    source: Name | None = None

    @model_serializer(mode="wrap")
    def serialize(self, handler: SerializerFunctionWrapHandler) -> Object:
        # An existing approved single-namespace plan must retain the same signed-off fields.
        return {k: v for k, v in handler(self).items() if v is not None}

    def check_sources(self, entries: list[BackupNamespace] | list[RestoreNamespace]) -> None:
        if self.cluster_endpoint != self.endpoint:
            raise ValueError("请在目标集群登记备份存储")
        names = {item.source for item in entries}
        if len(names) != len(entries) or any(
            name.startswith("kube-") or name in {"default", "flux-system", self.namespace} for name in names
        ):
            raise ValueError("仅支持不重复的独立业务命名空间")
        if sum(item.volumes for item in entries) != self.expected_volumes:
            raise ValueError("各业务预期卷数之和与方案总数不符")
        if len(self.summary()) > 512:
            raise ValueError("变更范围过长，请拆分为多个可审核方案")


class BackupPlan(StoragePlan):
    action: Literal["backup"]
    source_uid: Uid | None = None
    ttl_hours: int = Field(ge=1, le=8760, default=720)
    namespaces: list[BackupNamespace] | None = Field(default=None, min_length=1, max_length=8)

    @property
    def entries(self) -> list[BackupNamespace]:
        if self.namespaces is not None:
            return self.namespaces
        if self.source is None or self.source_uid is None:
            raise ValueError("缺少备份来源或唯一标识")
        return [BackupNamespace(source=self.source, source_uid=self.source_uid, volumes=self.expected_volumes)]

    @model_validator(mode="after")
    def valid(self) -> Self:
        if self.namespaces is not None and (self.source is not None or self.source_uid is not None):
            raise ValueError("不得混用单一与批量来源")
        self.check_sources(self.entries)
        if len({item.source_uid for item in self.entries}) != len(self.entries):
            raise ValueError("命名空间标识重复")
        return self

    def summary(self) -> str:
        names = self.source or "、".join(f"{v.source}（{v.volumes} 卷）" for v in self.entries)
        return (f"备份 {names} 至 {self.storage}，预期卷快照 {self.expected_volumes} 个，"
                f"保留 {self.ttl_hours} 小时。不含密钥、身份及授权。")


class RestorePlan(StoragePlan):
    action: Literal["restore"]
    backup: Name
    backup_uid: Uid
    target: Name | None = None
    namespaces: list[RestoreNamespace] | None = Field(default=None, min_length=1, max_length=8)

    @property
    def entries(self) -> list[RestoreNamespace]:
        if self.namespaces is not None:
            return self.namespaces
        if self.source is None or self.target is None:
            raise ValueError("缺少恢复来源或目标")
        return [RestoreNamespace(source=self.source, target=self.target, volumes=self.expected_volumes)]

    @property
    def mapping(self) -> dict[str, str]:
        return {item.source: item.target for item in self.entries}

    @model_validator(mode="after")
    def valid(self) -> Self:
        if self.namespaces is not None and (self.source is not None or self.target is not None):
            raise ValueError("不得混用单一与批量恢复目标")
        self.check_sources(self.entries)
        targets = set(self.mapping.values())
        if len(targets) != len(self.entries) or any(
            not target.startswith("restore-") or target in self.mapping or target == self.namespace
            for target in targets
        ):
            raise ValueError("恢复目标必须是互不重复的独立新命名空间")
        return self

    def summary(self) -> str:
        names = (f"{self.source} 至空目标 {self.target}" if self.source else
                 "、".join(f"{v.source} → {v.target}（{v.volumes} 卷）" for v in self.entries))
        return (f"从 {self.storage} 的 {self.backup} 恢复 {names}，"
                f"预期卷 {self.expected_volumes} 个。不覆盖现有对象。")
