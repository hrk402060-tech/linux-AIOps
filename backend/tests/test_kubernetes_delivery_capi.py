from copy import deepcopy

import pytest
from pydantic import ValidationError

from src.services.kubernetes_delivery_capi import ScalePlan, UpgradePlan, run
from src.services.kubernetes_delivery_types import MARKER, Blocked


BASE = {
    "id": "grow", "label": "扩容测试", "cluster_id": "workload", "identity": "isolated",
    "cluster_endpoint": "https://work.example.test:6443", "endpoint": "https://manager.example.test:6443",
    "namespace": "team", "capi_uid": "11111111-1111-4111-8111-111111111111", "cluster_class": "standard",
    "capi_cluster": "workload-a", "expected_generation": 7, "current_version": "v1.32.2",
}
SCALE = dict(BASE, action="scale", deployment="workers-a", current_replicas=2, target_replicas=3)
UPGRADE = dict(BASE, action="upgrade", target_version="v1.33.1")
ROOT = "/apis/cluster.x-k8s.io/v1beta2/namespaces/team"
PATH = f"{ROOT}/clusters/workload-a"
OP = "11111111-1111-4111-8111-222222222222"


def _counts(n: int) -> dict[str, int]:
    return dict(desiredReplicas=n, replicas=n, readyReplicas=n, availableReplicas=n, upToDateReplicas=n)


def _cluster() -> dict:
    positive = [
        "Available", "ControlPlaneAvailable", "WorkersAvailable", "TopologyReconciled",
        "ControlPlaneMachinesReady", "WorkerMachinesReady", "ControlPlaneMachinesUpToDate",
        "WorkerMachinesUpToDate", "InfrastructureReady",
    ]
    negative = ["Paused", "ScalingUp", "ScalingDown", "RollingOut", "Remediating", "Deleting"]
    return {
        "apiVersion": "cluster.x-k8s.io/v1beta2", "kind": "Cluster",
        "metadata": {
            "namespace": "team", "name": "workload-a", "uid": BASE["capi_uid"],
            "generation": 7, "resourceVersion": "428", "annotations": {"example.test/keep": "existing"},
        },
        "spec": {
            "controlPlaneEndpoint": {"host": "work.example.test", "port": 6443},
            "topology": {
                "classRef": {"name": "standard"}, "version": "v1.32.2", "controlPlane": {"replicas": 1},
                "workers": {"machineDeployments": [
                    {"name": "other", "class": "x", "replicas": 1},
                    {"name": "workers-a", "class": "x", "replicas": 2},
                ]},
            },
        },
        "status": {"observedGeneration": 7, "controlPlane": _counts(1), "workers": _counts(3),
                   "conditions": [dict(type=name, observedGeneration=7, status="True" if name in positive else "False")
                                  for name in positive + negative]},
    }


@pytest.mark.parametrize("patch", [
    {"target_replicas": 2}, {"target_replicas": 103}, {"target_replicas": True}, {"current_replicas": "2"},
    {"deployment": "../other"}, {"capi_cluster": "bad/path"}, {"expected_generation": False},
    {"endpoint": BASE["cluster_endpoint"]}, {"capi_uid": ""}, {"unknown": "extra"},
])
def test_invalid_scale(patch: dict) -> None:
    with pytest.raises(ValidationError):
        ScalePlan.model_validate(SCALE | patch)


@pytest.mark.parametrize("version", ["v1.31.9", "1.32.7", "v1.32.2", "v1.34.0", "v2.0.0", "v1.33.1-alpha"])
def test_invalid_upgrade(version: str) -> None:
    with pytest.raises(ValidationError):
        UpgradePlan.model_validate(UPGRADE | {"target_version": version})


def _machines(count: int, version: str) -> dict:
    items = []
    for i in range(count):
        labels = {"cluster.x-k8s.io/cluster-name": "workload-a"}
        if i == 0:
            labels["cluster.x-k8s.io/control-plane"] = ""
        else:
            labels["topology.cluster.x-k8s.io/deployment-name"] = "other" if i == 1 else "workers-a"
        items.append({
            "kind": "Machine", "apiVersion": "cluster.x-k8s.io/v1beta2",
            "metadata": {"generation": 1, "namespace": "team", "name": f"m{i}", "labels": labels},
            "spec": {"clusterName": "workload-a", "version": version},
            "status": {"nodeRef": {"name": f"node{i}"}, "observedGeneration": 1,
                       "conditions": [dict(type=name, observedGeneration=1, status="True")
                                      for name in ["Ready", "UpToDate", "NodeReady"]]},
        })
    return {"kind": "MachineList", "apiVersion": "cluster.x-k8s.io/v1beta2", "metadata": {}, "items": items}


class Transport:
    def __init__(self) -> None:
        self.cluster = _cluster()
        self.machines = _machines(4, "v1.32.2")
        self.calls: list[list[dict]] = []

    def get(self, path: str) -> dict:
        if path == PATH:
            return deepcopy(self.cluster)
        assert path == f"{ROOT}/machines?labelSelector=cluster.x-k8s.io%2Fcluster-name%3Dworkload-a"
        return deepcopy(self.machines)

    def patch(self, path: str, body: list[dict]) -> dict:
        self.calls.append(body)
        assert path == PATH
        checks = {op["path"]: op["value"] for op in body if op["op"] == "test"}
        assert checks["/metadata/uid"] == BASE["capi_uid"]
        assert checks["/metadata/resourceVersion"] == "428"
        assert checks["/metadata/generation"] == 7
        for op in body:
            parts = [part.replace("~1", "/") for part in op["path"].split("/")]
            item = self.cluster
            for key in parts[1:-1]:
                item = item[int(key)] if isinstance(item, list) else item[key]
            if op["op"] == "test":
                assert item[parts[-1]] == op["value"]
            else:
                assert op["op"] in {"add", "replace"}
                item[parts[-1]] = op["value"]
        self.cluster["metadata"].update(generation=8, resourceVersion="429")
        return deepcopy(self.cluster)

    def create(self, path: str, body: dict) -> dict:
        raise AssertionError("No object creation expected")

    def complete(self, replicas: int, version: str) -> None:
        state = self.cluster["status"]
        state.update(observedGeneration=8, workers=_counts(replicas))
        for cond in state["conditions"]:
            cond["observedGeneration"] = 8
        self.machines = _machines(replicas + 1, version)


@pytest.mark.parametrize("plan", [ScalePlan.model_validate(SCALE), UpgradePlan.model_validate(UPGRADE)])
def test_atomic_patch_and_read_back(plan: ScalePlan | UpgradePlan) -> None:
    client = Transport()
    assert run(plan, client, OP, check=False).status == "running"
    assert client.cluster["metadata"]["annotations"] == {"example.test/keep": "existing", MARKER: OP}
    assert run(plan, client, OP, check=True).status == "running"
    topology = client.cluster["spec"]["topology"]
    if plan.action == "scale":
        assert [m["replicas"] for m in topology["workers"]["machineDeployments"]] == [1, 3]
        client.complete(4, "v1.32.2")
    else:
        assert topology["version"] == "v1.33.1"
        client.complete(3, "v1.33.1")
    assert run(plan, client, OP, check=True).status == "succeeded"
    client.cluster["metadata"]["generation"] = 9
    assert run(plan, client, OP, check=True).status == "unknown"
    assert len(client.calls) == 1


@pytest.mark.parametrize("field,value", [
    ("metadata.uid", "recreated"), ("metadata.name", "other"), ("metadata.namespace", "other"),
    ("metadata.generation", 6), ("metadata.resourceVersion", ""), ("spec.paused", True),
    ("metadata.deletionTimestamp", "2026-12-30"), ("spec.topology.version", "v1.30.0"),
    ("spec.topology.classRef.namespace", "other"), ("spec.topology.classRef.name", "other"),
    ("spec.controlPlaneEndpoint.host", "other.test"), ("spec.controlPlaneEndpoint.port", 8443),
    ("status.workers.upToDateReplicas", 1), ("status.controlPlane.readyReplicas", False),
    ("status.observedGeneration", 6), ("spec.topology.workers.machinePools", [{}]),
    ("spec.topology.workers.machineDeployments.1.replicas", 3),
    ("spec.topology.workers.machineDeployments.1.name", "other"),
    ("status.conditions.3.status", "False"), ("status.conditions.4.observedGeneration", 6),
    ("status.conditions.10.status", "True"), ("spec.topology.workers.machineDeployments.1.version", "v1.32.2"),
    ("spec.topology.workers.machineDeployments.1.metadata.annotations",
     {"cluster.x-k8s.io/cluster-api-autoscaler-node-group-max-size": "10"}),
])
def test_guard_before_mutating(field: str, value: object) -> None:
    client = Transport()
    item = client.cluster
    *keys, leaf = field.split(".")
    for key in keys:
        item = item[int(key)] if isinstance(item, list) else item.setdefault(key, {})
    item[leaf] = value
    with pytest.raises(Blocked):
        run(ScalePlan.model_validate(SCALE), client, OP, check=False)
    assert not client.calls


@pytest.mark.parametrize("fault", ["version", "duplicate", "missing", "stale", "condition", "marker", "paused"])
def test_do_not_report_false_upgrade_success(fault: str) -> None:
    client = Transport()
    p = UpgradePlan.model_validate(UPGRADE)
    del client.cluster["metadata"]["annotations"]
    run(p, client, OP, check=False)
    client.complete(3, "v1.33.1")
    worker = client.machines["items"][-1]
    if fault == "version":
        worker["spec"]["version"] = "v1.32.2"
    elif fault == "duplicate":
        worker["status"]["nodeRef"]["name"] = "node0"
    elif fault == "missing":
        client.machines["metadata"]["continue"] = "more"
    elif fault == "stale":
        worker["status"]["observedGeneration"] = 0
    elif fault == "condition":
        worker["status"]["conditions"][1]["status"] = "False"
    elif fault == "marker":
        client.cluster["metadata"]["annotations"][MARKER] = "other"
    else:
        client.cluster["metadata"]["annotations"]["cluster.x-k8s.io/paused"] = ""
    assert run(p, client, OP, check=True).status in {"running", "unknown"}
    assert len(client.calls) == 1


def test_transport_break_after_write_is_not_replayed() -> None:
    class Interrupted(Transport):
        def patch(self, path: str, body: list[dict]) -> dict:
            super().patch(path, body)
            raise TimeoutError

    client = Interrupted()
    plan = ScalePlan.model_validate(SCALE)
    with pytest.raises(TimeoutError):
        run(plan, client, OP, check=False)
    assert run(plan, client, OP, check=True).status == "running"
    client.complete(4, "v1.32.2")
    assert run(plan, client, OP, check=True).status == "succeeded"
    assert len(client.calls) == 1


def test_inconclusive_receipt_and_concurrent_changes() -> None:
    class Changed(Transport):
        def patch(self, path: str, body: list[dict]) -> dict:
            super().patch(path, body)
            return {}

        def get(self, path: str) -> dict:
            if self.calls and path != PATH:
                self.cluster["metadata"]["resourceVersion"] = "540"
            return super().get(path)

    client = Changed()
    plan = UpgradePlan.model_validate(UPGRADE)
    assert run(plan, client, OP, check=False).status == "unknown"
    client.complete(3, "v1.33.1")
    assert run(plan, client, OP, check=True).status == "unknown"
    assert len(client.calls) == 1


@pytest.mark.parametrize("fault", ["autoscale", "paused", "obsolete", "progress", "truncated"])
def test_competing_or_unready_machine_states_block_writes(fault: str) -> None:
    client = Transport()
    machine = client.machines["items"][1]
    if fault == "autoscale":
        client.cluster["spec"]["topology"]["workers"]["machineDeployments"][1]["replicas"] = None
    elif fault == "paused":
        machine["metadata"]["annotations"] = {"cluster.x-k8s.io/paused": ""}
    elif fault == "obsolete":
        machine["spec"]["version"] = "v1.31.1"
    elif fault == "progress":
        machine["status"]["conditions"].append(dict(type="Updating", status="True", observedGeneration=1))
    else:
        client.machines["metadata"]["remainingItemCount"] = 1
    with pytest.raises(Blocked):
        run(ScalePlan.model_validate(SCALE), client, OP, check=False)
    assert not client.calls
