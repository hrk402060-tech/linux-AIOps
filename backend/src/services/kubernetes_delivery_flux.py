"""Install or move one verified Flux release between pinned OCIRepository objects."""
import hashlib
import json
import re

from src.services.kubernetes_delivery_flux_plan import CurrentRelease, HelmPlan, UID_PATTERN
from src.services.kubernetes_delivery_types import Blocked, Client, HelmReceipt, MARKER, Object, Outcome

_MARKER_PATH = "/metadata/annotations/linux-ops.io~1operation-id"


def _map(value: object) -> Object:
    return value if isinstance(value, dict) else {}


def _condition(state: Object, name: str) -> bool:
    items = state.get("conditions")
    return isinstance(items, list) and any(
        isinstance(item, dict) and item.get("type") == name and item.get("status") == "True"
        for item in items
    )


def _ready(state: Object) -> bool:
    items = state.get("conditions")
    if not isinstance(items, list) or _condition(state, "Reconciling") or _condition(state, "Stalled"):
        return False
    ready = [item for item in items if isinstance(item, dict) and item.get("type") == "Ready"]
    if len(ready) != 1 or ready[0].get("status") != "True":
        return False
    generation = ready[0].get("observedGeneration", state.get("observedGeneration"))
    return type(generation) is int and generation == state.get("observedGeneration")


def _pinned(plan: HelmPlan, source: HelmPlan | CurrentRelease, client: Client) -> bool:
    path = f"/apis/source.toolkit.fluxcd.io/v1/namespaces/{plan.namespace}/ocirepositories/{source.repository}"
    repo = client.get(path) or {}
    meta, spec, state = (_map(repo.get(k)) for k in ("metadata", "spec", "status"))
    revision = str(_map(state.get("artifact")).get("revision", ""))
    return (meta.get("uid") == source.repository_uid and not meta.get("deletionTimestamp")
            and meta.get("name") == source.repository and meta.get("namespace") == plan.namespace
            and type(meta.get("generation")) is int and meta["generation"] > 0
            and type(state.get("observedGeneration")) is int and meta["generation"] == state["observedGeneration"]
            and not spec.get("suspend") and _map(spec.get("ref")) == {"digest": source.chart_digest}
            and revision.split("@")[-1] == source.chart_digest and _ready(state))


def _spec(plan: HelmPlan, repository: str) -> Object:
    return {"releaseName": plan.release, "interval": "10m", "timeout": "5m", "targetNamespace": plan.namespace,
            "chartRef": {"kind": "OCIRepository", "name": repository},
            "serviceAccountName": "linux-ops-helm-installer",
            "install": {"crds": "Skip", "disableHooks": True, "createNamespace": False,
                        "remediation": {"retries": 0, "remediateLastFailure": True}},
            "upgrade": {"crds": "Skip", "disableHooks": True,
                        "remediation": {"strategy": "rollback", "retries": 0, "remediateLastFailure": True}}}


def document(plan: HelmPlan, operation_id: str) -> Object:
    return {"apiVersion": "helm.toolkit.fluxcd.io/v2", "kind": "HelmRelease",
            "metadata": {"name": plan.release, "namespace": plan.namespace, "annotations": {MARKER: operation_id}},
            "spec": _spec(plan, plan.repository)}


def spec_digest(spec: Object) -> str:
    return hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _managed_spec(plan: HelmPlan, repository: str, spec: Object) -> bool:
    expected = _spec(plan, repository)
    if spec.get("suspend") is False:
        expected["suspend"] = False
    if "namespace" in _map(spec.get("chartRef")):
        _map(expected["chartRef"])["namespace"] = plan.namespace
    return spec_digest(spec) == spec_digest(expected)


def _receipt(plan: HelmPlan, row: Object, operation_id: str, *, prior: bool) -> HelmReceipt | None:
    meta, spec = _map(row.get("metadata")), _map(row.get("spec"))
    old = plan.current
    revision = (old.revision if old else 0) + int(not prior)
    generation = (old.generation if old else 0) + int(not prior)
    uid = meta.get("uid")
    if (row.get("apiVersion") != "helm.toolkit.fluxcd.io/v2" or row.get("kind") != "HelmRelease"
            or meta.get("name") != plan.release or meta.get("namespace") != plan.namespace
            or meta.get("deletionTimestamp") or _map(meta.get("annotations")).get(MARKER) != operation_id
            or not isinstance(uid, str) or not re.fullmatch(UID_PATTERN, uid) or (old and uid != old.release_uid)
            or type(meta.get("generation")) is not int or meta["generation"] != generation
            or not _managed_spec(plan, old.repository if old and prior else plan.repository, spec)):
        return None
    return HelmReceipt(uid, generation, revision, spec_digest(spec))


def _state(plan: HelmPlan, row: Object, operation_id: str, *, prior: bool = False) -> Outcome:
    receipt = _receipt(plan, row, operation_id, prior=prior)
    if receipt is None:
        return Outcome("unknown", "发布身份、规格或代次与工单不匹配")
    status = _map(row.get("status"))
    if type(status.get("observedGeneration")) is not int or receipt.generation != status["observedGeneration"]:
        return Outcome("running", "等待 Helm 控制器核验本次修订", receipt)
    if _condition(status, "Stalled"):
        return Outcome("failed", "控制器已停止本次发布，请核对发布事件", receipt)
    history = status.get("history")
    head = _map(history[0]) if isinstance(history, list) and history else {}
    if not _ready(status):
        return Outcome("running", "发布尚未就绪", receipt)
    source = plan.current if prior and plan.current else plan
    if (status.get("lastAttemptedRevisionDigest") != source.chart_digest or head.get("status") != "deployed"
            or head.get("name") != plan.release or head.get("namespace") != plan.namespace
            or str(head.get("chartVersion", "")).partition("+")[0] != source.chart_version
            or type(head.get("version")) is not int or head["version"] != receipt.revision):
        return Outcome("unknown", "发布修订或已部署版本与申请不一致", receipt)
    return Outcome("succeeded", f"{plan.release} 已就绪，Chart {source.chart_version}，修订 {receipt.revision}，"
                   f"UID {receipt.uid}，代次 {receipt.generation}，工单 {operation_id}", receipt)


def patch_body(plan: HelmPlan, operation_id: str, version: object, spec: Object) -> list[Object]:
    old = plan.current
    if (not old or not isinstance(version, str) or not version or not _managed_spec(plan, old.repository, spec)
            or not re.fullmatch(UID_PATTERN, operation_id) or operation_id == old.operation_id):
        raise Blocked("发布修订或批准内容无效")
    return [
        {"op": "test", "path": "/metadata/uid", "value": old.release_uid},
        {"op": "test", "path": "/metadata/resourceVersion", "value": version},
        {"op": "test", "path": "/metadata/generation", "value": old.generation},
        {"op": "test", "path": _MARKER_PATH, "value": old.operation_id},
        {"op": "test", "path": "/spec", "value": spec},
        {"op": "replace", "path": "/spec/chartRef/name", "value": plan.repository},
        {"op": "replace", "path": _MARKER_PATH, "value": operation_id},
    ]


def run(plan: HelmPlan, client: Client, operation_id: str, *, check: bool, verified_spec: str = "") -> Outcome:
    old = plan.current
    if not _pinned(plan, plan, client):
        if check:
            return Outcome("unknown", "无法核实软件包来源和固定摘要")
        raise Blocked("受信软件包尚未就绪、已替换或与批准摘要不符")
    path = f"/apis/helm.toolkit.fluxcd.io/v2/namespaces/{plan.namespace}/helmreleases"
    target = f"{path}/{plan.release}"
    current = client.get(target)
    if check:
        return _state(plan, current or {}, operation_id)
    if old:
        state = _state(plan, current or {}, old.operation_id, prior=True)
        if (not current or state.status != "succeeded" or not state.receipt
                or state.receipt.spec_digest != verified_spec or not _pinned(plan, old, client)):
            raise Blocked("当前发布或原来源与已核验记录不符，未提交变更")
        body = patch_body(plan, operation_id, _map(current.get("metadata")).get("resourceVersion"), _map(current["spec"]))
        response = client.patch(target, body)
    else:
        if current is not None:
            raise Blocked("同名发布已存在，禁止覆盖")
        response = client.create(path, document(plan, operation_id))
    receipt = _receipt(plan, response, operation_id, prior=False)
    if receipt is None:
        return Outcome("unknown", "发布回执身份未确认，请核对原工单")
    return Outcome("running", "变更已受理，等待核对实际发布结果", receipt)
