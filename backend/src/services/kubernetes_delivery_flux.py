"""Install a fixed, digest-pinned Helm workload through Flux."""
from typing import Annotated, Literal

from pydantic import Field, model_validator

from src.services.kubernetes_delivery_types import ActionPlan, Blocked, Client, MARKER, Name, Object, Outcome


class HelmPlan(ActionPlan):
    action: Literal["helm"]
    release: Annotated[Name, Field(max_length=53)]
    repository: Name
    repository_uid: str = Field(pattern=r"^[a-f0-9-]{36}$")
    chart_digest: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    chart_version: str = Field(pattern=r"^\d+\.\d+\.\d+(-[a-zA-Z0-9.-]+)?$", max_length=64)

    @model_validator(mode="after")
    def local_target(self) -> "HelmPlan":
        if self.endpoint != self.cluster_endpoint or self.namespace.startswith("kube-") or (
            self.namespace in {"default", "flux-system"}
        ):
            raise ValueError("仅允许已登记集群的独立工作负载命名空间")
        return self

    def summary(self) -> str:
        return (f"安装 {self.namespace}/{self.release}，来源 {self.repository}，"
                f"版本 {self.chart_version}，{self.chart_digest}；不替换已有发布。")


def _map(value: object) -> Object:
    return value if isinstance(value, dict) else {}


def _condition(state: Object, name: str) -> bool:
    items = state.get("conditions")
    return isinstance(items, list) and any(
        isinstance(item, dict) and item.get("type") == name and item.get("status") == "True"
        for item in items
    )


def _pinned(plan: HelmPlan, repo: Object) -> bool:
    meta, spec, state = (_map(repo.get(k)) for k in ("metadata", "spec", "status"))
    revision = str(_map(state.get("artifact")).get("revision", ""))
    return (meta.get("uid") == plan.repository_uid and not meta.get("deletionTimestamp")
            and meta.get("generation") and meta["generation"] == state.get("observedGeneration")
            and not spec.get("suspend") and _map(spec.get("ref")).get("digest") == plan.chart_digest
            and revision.split("@")[-1] == plan.chart_digest and _condition(state, "Ready")) is True


def _state(plan: HelmPlan, row: Object, operation_id: str) -> Outcome:
    meta, status, spec = (_map(row.get(k)) for k in ("metadata", "status", "spec"))
    ref = _map(spec.get("chartRef"))
    if (meta.get("name") != plan.release or meta.get("namespace") != plan.namespace
            or meta.get("deletionTimestamp") or _map(meta.get("annotations")).get(MARKER) != operation_id
            or ref.get("name") != plan.repository or ref.get("kind") != "OCIRepository"
            or ref.get("namespace", plan.namespace) != plan.namespace or spec.get("suspend")
            or spec.get("serviceAccountName") != "linux-ops-helm-installer" or spec.get("kubeConfig")
            or spec.get("values") or spec.get("valuesFrom") or spec.get("postRenderers")
            or spec.get("releaseName") != plan.release or spec.get("targetNamespace") != plan.namespace):
        return Outcome("unknown", "当前发布与工单不匹配")
    if not meta.get("generation") or meta["generation"] != status.get("observedGeneration"):
        return Outcome("running", "等待 Helm 控制器核验本次修订")
    if _condition(status, "Stalled"):
        return Outcome("failed", "控制器已停止本次发布，请核对发布事件")
    history = status.get("history")
    head = _map(history[0]) if isinstance(history, list) and history else {}
    if not _condition(status, "Ready"):
        return Outcome("running", "发布尚未就绪")
    if (status.get("lastAttemptedRevisionDigest") != plan.chart_digest or head.get("status") != "deployed"
            or head.get("name") != plan.release or head.get("namespace") != plan.namespace
            or str(head.get("chartVersion", "")).partition("+")[0] != plan.chart_version
            or type(head.get("version")) is not int or head["version"] < 1):
        return Outcome("unknown", "发布修订或已部署版本与申请不一致")
    return Outcome("succeeded", f"{plan.release} 已就绪，Chart {plan.chart_version}，修订 {head['version']}")


def run(plan: HelmPlan, client: Client, operation_id: str, *, check: bool) -> Outcome:
    ns = plan.namespace
    repo = client.get(f"/apis/source.toolkit.fluxcd.io/v1/namespaces/{ns}/ocirepositories/{plan.repository}")
    if not _pinned(plan, repo or {}):
        if check:
            return Outcome("unknown", "无法核实软件包来源和固定摘要")
        raise Blocked("受信软件包尚未就绪、已替换或与批准摘要不符")
    path = f"/apis/helm.toolkit.fluxcd.io/v2/namespaces/{ns}/helmreleases"
    old = client.get(f"{path}/{plan.release}")
    if check:
        return _state(plan, old or {}, operation_id)
    if old is not None:
        raise Blocked("同名发布已存在，禁止覆盖")
    spec = {"releaseName": plan.release, "interval": "10m", "timeout": "5m", "targetNamespace": ns,
            "chartRef": {"kind": "OCIRepository", "name": plan.repository},
            "serviceAccountName": "linux-ops-helm-installer",
            "install": {"crds": "Skip", "disableHooks": True, "createNamespace": False,
                        "remediation": {"retries": 0, "remediateLastFailure": True}},
            "upgrade": {"crds": "Skip", "disableHooks": True,
                        "remediation": {"strategy": "rollback", "retries": 0, "remediateLastFailure": True}}}
    row = client.create(path, {"apiVersion": "helm.toolkit.fluxcd.io/v2", "kind": "HelmRelease",
                               "metadata": {"name": plan.release, "namespace": ns,
                                            "annotations": {MARKER: operation_id}}, "spec": spec})
    return _state(plan, row, operation_id)
