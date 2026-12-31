from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.services.kubernetes_kubeconfig import KubernetesClusterError, normalize_endpoint

if TYPE_CHECKING:
    from src.services.kubernetes_delivery_flux_plan import HelmAdoptionPlan, HelmPlan


Name = Annotated[str, Field(max_length=63, pattern=r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")]
Action = Literal["scale", "upgrade", "backup", "restore", "helm", "helm_adopt"]
Object = dict[str, object]
MARKER = "linux-ops.io/operation-id"


class Blocked(Exception):
    """A verified rejection before a write was accepted."""


class Client(Protocol):
    def get(self, path: str) -> Object | None: ...
    def create(self, path: str, body: Object) -> Object: ...
    def patch(self, path: str, body: list[Object]) -> Object: ...


class ActionPlan(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, str_strip_whitespace=True)
    id: Name
    label: str = Field(min_length=1, max_length=96, pattern=r"^[^\x00-\x1f\x7f]+$")
    action: Action
    cluster_id: Name
    cluster_endpoint: str
    endpoint: str
    identity: Name
    namespace: Name

    @field_validator("endpoint", "cluster_endpoint")
    @classmethod
    def valid_endpoint(cls, value: str) -> str:
        try:
            return normalize_endpoint(value)
        except KubernetesClusterError as exc:
            raise ValueError("集群地址格式错误") from exc

    def summary(self) -> str:
        return self.label


@dataclass(frozen=True)
class HelmOrigin:
    operation_id: str
    release_uid: str
    namespace_uid: str
    repository_uid: str
    repository_generation: int
    repository_spec_digest: str
    marker: str | None


@dataclass(frozen=True)
class Profile:
    id: str
    label: str
    action: Action
    summary: str
    available: bool
    reason: str
    digest: str
    helm: "HelmPlan | HelmAdoptionPlan | None" = None
    trust_digest: str = ""
    verified_spec: str = ""
    origin: HelmOrigin | None = None


@dataclass(frozen=True)
class HelmReceipt:
    uid: str
    generation: int
    revision: int
    spec_digest: str


@dataclass(frozen=True)
class Outcome:
    status: Literal["failed", "running", "succeeded", "unknown"]
    result: str
    receipt: HelmReceipt | None = None
