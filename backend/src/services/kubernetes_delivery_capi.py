"""Bounded Cluster API v1beta2 operations on explicit ClusterClass topologies."""

from collections import Counter
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, model_validator

from src.services.kubernetes_delivery_types import MARKER, ActionPlan, Blocked, Client, Name, Object, Outcome


Version = Annotated[str, Field(pattern=r"^v1\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,3})$")]
_API = "cluster.x-k8s.io/v1beta2"
_POSITIVE = {
    "Available", "ControlPlaneAvailable", "WorkersAvailable", "TopologyReconciled", "InfrastructureReady",
    "ControlPlaneMachinesReady", "WorkerMachinesReady", "ControlPlaneMachinesUpToDate", "WorkerMachinesUpToDate",
}
_NEGATIVE = {"Paused", "RollingOut", "ScalingUp", "ScalingDown", "Remediating", "Deleting", "Updating"}
_COUNTS = ("desiredReplicas", "replicas", "readyReplicas", "availableReplicas", "upToDateReplicas")


class _CapiPlan(ActionPlan):
    capi_cluster: Name
    capi_uid: str = Field(pattern=r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$")
    cluster_class: Name
    expected_generation: int = Field(gt=0, lt=2**63 - 1)
    current_version: Version

    @model_validator(mode="after")
    def distinct_endpoints(self) -> Self:
        if self.cluster_endpoint == self.endpoint:
            raise ValueError("须使用独立管理集群")
        return self


class ScalePlan(_CapiPlan):
    action: Literal["scale"]
    deployment: Name
    current_replicas: int = Field(ge=0, le=9999)
    target_replicas: int = Field(gt=0, le=10000)

    @model_validator(mode="after")
    def validate_growth(self) -> Self:
        if not 1 <= self.target_replicas - self.current_replicas <= 100:
            raise ValueError("每次只允许增设 1 至 100 个节点")
        return self

    def summary(self) -> str:
        return f"{self.namespace}/{self.capi_cluster} · 节点池 {self.deployment} · {self.current_replicas} → {self.target_replicas} 台"


class UpgradePlan(_CapiPlan):
    action: Literal["upgrade"]
    target_version: Version

    @model_validator(mode="after")
    def validate_upgrade(self) -> Self:
        current = tuple(map(int, self.current_version[1:].split(".")))
        target = tuple(map(int, self.target_version[1:].split(".")))
        if target <= current or target[1] > current[1] + 1:
            raise ValueError("升级目标必须更高且不得跳过小版本")
        return self

    def summary(self) -> str:
        return f"{self.namespace}/{self.capi_cluster} · Kubernetes {self.current_version} → {self.target_version}"


def _obj(value: object) -> Object:
    return value if isinstance(value, dict) else {}


def _expected(value: object, number: int) -> bool:
    return type(value) is int and value == number


def _identity(plan: _CapiPlan, cluster: Object, *, check: bool) -> bool:
    meta, spec = _obj(cluster.get("metadata")), _obj(cluster.get("spec"))
    endpoint = _obj(spec.get("controlPlaneEndpoint"))
    bound = urlsplit(plan.cluster_endpoint)
    ref = _obj(_obj(spec.get("topology")).get("classRef"))
    annotations = meta.get("annotations", {})
    return (
        cluster.get("apiVersion") == _API and cluster.get("kind") == "Cluster"
        and meta.get("name") == plan.capi_cluster and meta.get("namespace") == plan.namespace
        and meta.get("uid") == plan.capi_uid and not meta.get("deletionTimestamp")
        and isinstance(meta.get("resourceVersion"), str) and bool(meta.get("resourceVersion"))
        and _expected(meta.get("generation"), plan.expected_generation + int(check))
        and isinstance(annotations, dict) and "cluster.x-k8s.io/paused" not in annotations
        and spec.get("paused", False) is False and endpoint.get("host") == bound.hostname
        and _expected(endpoint.get("port"), bound.port or 443) and ref.get("name") == plan.cluster_class
        and ref.get("namespace", plan.namespace) == plan.namespace
    )


def _layout(topology: Object) -> dict[str, int]:
    workers = _obj(topology.get("workers"))
    deployments = workers.get("machineDeployments")
    if not isinstance(deployments, list) or workers.get("machinePools"):
        return {}
    layout: dict[str, int] = {}
    for item in deployments:
        row = _obj(item)
        name, replicas = row.get("name"), row.get("replicas")
        annotations = _obj(row.get("metadata")).get("annotations", {})
        if (not isinstance(name, str) or not name or name in layout or type(replicas) is not int
                or replicas < 0 or row.get("version") or not isinstance(annotations, dict)
                or any("autoscaler-node-group-" in k or k.endswith(("/defer-upgrade", "/hold-upgrade-sequence"))
                       for k in annotations)):
            return {}
        layout[name] = replicas
    return layout


def _settled(resource: Object, positive: set[str]) -> bool:
    gen = _obj(resource.get("metadata")).get("generation")
    status = _obj(resource.get("status"))
    conditions = status.get("conditions")
    if (type(gen) is not int or gen <= 0 or not _expected(status.get("observedGeneration"), gen)
            or not isinstance(conditions, list)):
        return False
    seen: set[str] = set()
    for condition in conditions:
        row = _obj(condition)
        key = row.get("type")
        if not isinstance(key, str) or key in seen:
            return False
        seen.add(key)
        if key in positive | _NEGATIVE and (
            row.get("status") != ("True" if key in positive else "False")
            or not _expected(row.get("observedGeneration"), gen)
        ):
            return False
    return positive <= seen


def _machines_ok(plan: _CapiPlan, machines: Object, expected: dict[str, int], version: str) -> bool:
    items = machines.get("items")
    if (machines.get("apiVersion") != _API or machines.get("kind") != "MachineList"
            or not isinstance(items, list) or len(items) != sum(expected.values())):
        return False
    nodes: set[str] = set()
    groups: Counter[str] = Counter()
    for item in items:
        machine = _obj(item)
        meta, spec, status = (_obj(machine.get(k)) for k in ("metadata", "spec", "status"))
        labels = _obj(meta.get("labels"))
        node = _obj(status.get("nodeRef")).get("name")
        group = ("@cp" if "cluster.x-k8s.io/control-plane" in labels
                 else labels.get("topology.cluster.x-k8s.io/deployment-name"))
        if (machine.get("apiVersion") != _API or machine.get("kind") != "Machine"
                or meta.get("deletionTimestamp") or meta.get("namespace") != plan.namespace
                or "cluster.x-k8s.io/paused" in _obj(meta.get("annotations"))
                or labels.get("cluster.x-k8s.io/cluster-name") != plan.capi_cluster
                or spec.get("clusterName") != plan.capi_cluster or spec.get("version") != version
                or not isinstance(node, str) or not node or node in nodes
                or not isinstance(group, str) or group not in expected
                or not _settled(machine, {"Ready", "UpToDate", "NodeReady"})):
            return False
        nodes.add(node)
        groups[group] += 1
    return groups == Counter(expected)


def _target(plan: ScalePlan | UpgradePlan, cluster: Object, op: str, *, check: bool) -> dict[str, int]:
    if not _identity(plan, cluster, check=check):
        return {}
    marker = _obj(_obj(cluster.get("metadata")).get("annotations")).get(MARKER)
    if (marker == op) != check:
        return {}
    topology = _obj(_obj(cluster.get("spec")).get("topology"))
    layout = _layout(topology)
    if not layout or "@cp" in layout:
        return {}
    version = plan.target_version if check and isinstance(plan, UpgradePlan) else plan.current_version
    if topology.get("version") != version:
        return {}
    if isinstance(plan, ScalePlan):
        replicas = plan.target_replicas if check else plan.current_replicas
        if layout.get(plan.deployment) != replicas:
            return {}
    cp = _obj(topology.get("controlPlane")).get("replicas")
    if type(cp) is not int or cp < 1:
        return {}
    return {**layout, "@cp": cp}


def _patch(plan: ScalePlan | UpgradePlan, cluster: Object, layout: dict[str, int], op: str) -> list[Object]:
    meta = _obj(cluster["metadata"])
    patch: list[Object] = [
        {"op": "test", "path": f"/metadata/{key}", "value": meta[key]}
        for key in ("uid", "generation", "resourceVersion")
    ]
    patch.append({"op": "test", "path": "/spec/topology/version", "value": plan.current_version})
    if isinstance(plan, ScalePlan):
        path = f"/spec/topology/workers/machineDeployments/{list(layout).index(plan.deployment)}"
        patch.extend([
            {"op": "test", "path": path + "/name", "value": plan.deployment},
            {"op": "test", "path": path + "/replicas", "value": plan.current_replicas},
            {"op": "replace", "path": path + "/replicas", "value": plan.target_replicas},
        ])
    else:
        patch.append({"op": "replace", "path": "/spec/topology/version", "value": plan.target_version})
    if "annotations" not in meta:
        patch.append({"op": "add", "path": "/metadata/annotations", "value": {}})
    patch.append({"op": "add", "path": "/metadata/annotations/" + MARKER.replace("/", "~1"), "value": op})
    return patch


def _ready(cluster: Object, layout: dict[str, int]) -> bool:
    status = _obj(cluster.get("status"))
    cp = layout["@cp"]
    for key, count in (("controlPlane", cp), ("workers", sum(layout.values()) - cp)):
        section = _obj(status.get(key))
        if not all(_expected(section.get(k), count) for k in _COUNTS):
            return False
    return _settled(cluster, _POSITIVE)


def run(plan: ScalePlan | UpgradePlan, client: Client, operation_id: str, *, check: bool) -> Outcome:
    prefix = f"/apis/{_API}/namespaces/{plan.namespace}"
    path = f"{prefix}/clusters/{plan.capi_cluster}"
    cluster = client.get(path) or {}
    layout = _target(plan, cluster, operation_id, check=check)
    if not layout:
        if check:
            return Outcome("unknown", "集群标识、操作编号或目标配置已变化，请核实原操作")
        raise Blocked("管理对象、集群地址、拓扑或初始状态与批准计划不符，未提交")
    if not _ready(cluster, layout):
        if check:
            return Outcome("running", "等待集群拓扑、控制面及工作节点就绪")
        raise Blocked("集群处于变更中或尚未就绪，未提交")
    version = plan.target_version if check and isinstance(plan, UpgradePlan) else plan.current_version
    machines = client.get(f"{prefix}/machines?labelSelector=cluster.x-k8s.io%2Fcluster-name%3D{plan.capi_cluster}")
    page = _obj(_obj(machines).get("metadata"))
    if not machines or page.get("continue") or not _expected(page.get("remainingItemCount", 0), 0):
        if check:
            return Outcome("unknown", "未获取完整机器清单，请核实原操作")
        raise Blocked("未获取完整机器清单，未提交")
    if not _machines_ok(plan, machines, layout, version):
        if check:
            return Outcome("running", "等待节点版本、数量及就绪状态与计划一致")
        raise Blocked("机器清单与初始计划不符或节点尚未就绪，未提交")
    if check:
        # The Cluster may have changed while the independent Machine list was read.
        current = client.get(path)
        if not current or _obj(current.get("metadata")) != _obj(cluster.get("metadata")):
            return Outcome("unknown", "核验期间管理对象已变化，请重新核对")
        return Outcome("succeeded", "集群目标、节点数量、版本和就绪状态均已核实")
    changed = client.patch(path, _patch(plan, cluster, layout, operation_id))
    if not _target(plan, changed, operation_id, check=True):
        return Outcome("unknown", "提交回执与计划不符，请按原操作编号核实")
    return Outcome("running", "变更已提交，等待管理集群协调完成")
