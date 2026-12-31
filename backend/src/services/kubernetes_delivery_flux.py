"""Install or move one verified Flux release between pinned OCIRepository objects."""
import hashlib
import json
import re

from src.services.kubernetes_delivery_flux_plan import CurrentRelease, HelmAdoptionPlan, HelmPlan, HelmTarget, UID_PATTERN
from src.services.kubernetes_delivery_types import Blocked, Client, HelmOrigin, HelmReceipt, MARKER, Object, Outcome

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


def _namespace(plan: HelmTarget, client: Client, uid: str) -> bool:
    obj = client.get(f"/api/v1/namespaces/{plan.namespace}") or {}
    meta = _map(obj.get("metadata"))
    return (obj.get("kind") == "Namespace" and obj.get("apiVersion") == "v1"
            and meta.get("name") == plan.namespace and meta.get("uid") == uid
            and not meta.get("deletionTimestamp") and _map(obj.get("status")).get("phase") == "Active")


def _pinned(plan: HelmTarget, source: HelmTarget | CurrentRelease, client: Client,
            origin: HelmOrigin | None = None) -> bool:
    path = f"/apis/source.toolkit.fluxcd.io/v1/namespaces/{plan.namespace}/ocirepositories/{source.repository}"
    repo = client.get(path) or {}
    meta, spec, state = (_map(repo.get(k)) for k in ("metadata", "spec", "status"))
    revision = str(_map(state.get("artifact")).get("revision", ""))
    if origin and source.repository_uid == origin.repository_uid:
        if (repo.get("apiVersion") != "source.toolkit.fluxcd.io/v1" or repo.get("kind") != "OCIRepository"
                or meta.get("generation") != origin.repository_generation
                or spec_digest(spec) != origin.repository_spec_digest):
            return False
    return (meta.get("uid") == source.repository_uid and not meta.get("deletionTimestamp")
            and meta.get("name") == source.repository and meta.get("namespace") == plan.namespace
            and type(meta.get("generation")) is int and meta["generation"] > 0
            and type(state.get("observedGeneration")) is int and meta["generation"] == state["observedGeneration"]
            and not spec.get("suspend") and _map(spec.get("ref")) == {"digest": source.chart_digest}
            and revision.split("@")[-1] == source.chart_digest and _ready(state))


def _spec(plan: HelmTarget, repository: str) -> Object:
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


def _managed_spec(plan: HelmTarget, repository: str, spec: Object) -> bool:
    expected = _spec(plan, repository)
    if spec.get("suspend") is False:
        expected["suspend"] = False
    if "namespace" in _map(spec.get("chartRef")):
        _map(expected["chartRef"])["namespace"] = plan.namespace
    return spec_digest(spec) == spec_digest(expected)


def _marker_matches(meta: Object, expected: str | None) -> bool:
    annotations = meta.get("annotations", {})
    if not isinstance(annotations, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in annotations.items()
    ):
        return False
    return MARKER not in annotations if expected is None else annotations.get(MARKER) == expected


def _resource_version(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"\S{1,256}", value))


def _receipt(plan: HelmPlan | HelmAdoptionPlan, row: Object, operation_id: str, *, prior: bool,
             origin: HelmOrigin | None = None) -> HelmReceipt | None:
    meta, spec = _map(row.get("metadata")), _map(row.get("spec"))
    old = plan if isinstance(plan, HelmAdoptionPlan) else plan.current
    increment = int(not prior and not isinstance(plan, HelmAdoptionPlan))
    revision = (old.revision if old else 0) + increment
    generation = (old.generation if old else 0) + increment
    expected = origin.marker if origin and operation_id == origin.operation_id else operation_id
    uid = meta.get("uid")
    if (row.get("apiVersion") != "helm.toolkit.fluxcd.io/v2" or row.get("kind") != "HelmRelease"
            or meta.get("name") != plan.release or meta.get("namespace") != plan.namespace
            or meta.get("deletionTimestamp") or not _marker_matches(meta, expected)
            or not isinstance(uid, str) or not re.fullmatch(UID_PATTERN, uid) or (old and uid != old.release_uid)
            or type(meta.get("generation")) is not int or meta["generation"] != generation
            or not _managed_spec(plan, old.repository if old and prior else plan.repository, spec)):
        return None
    return HelmReceipt(uid, generation, revision, spec_digest(spec))


def _state(plan: HelmPlan | HelmAdoptionPlan, row: Object, operation_id: str, *, prior: bool = False,
           origin: HelmOrigin | None = None) -> Outcome:
    receipt = _receipt(plan, row, operation_id, prior=prior, origin=origin)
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
    source = plan.current if prior and isinstance(plan, HelmPlan) and plan.current else plan
    if (status.get("lastAttemptedRevisionDigest") != source.chart_digest or head.get("status") != "deployed"
            or head.get("name") != plan.release or head.get("namespace") != plan.namespace
            or str(head.get("chartVersion", "")).partition("+")[0] != source.chart_version
            or type(head.get("version")) is not int or head["version"] != receipt.revision):
        return Outcome("unknown", "发布修订或已部署版本与申请不一致", receipt)
    return Outcome("succeeded", f"{plan.release} 已就绪，Chart {source.chart_version}，修订 {receipt.revision}，"
                   f"UID {receipt.uid}，代次 {receipt.generation}，工单 {operation_id}", receipt)


def adopt(plan: HelmAdoptionPlan, client: Client, operation_id: str) -> Outcome:
    origin = HelmOrigin(operation_id, plan.release_uid, plan.namespace_uid, plan.repository_uid,
                        plan.repository_generation, plan.repository_spec_digest[7:], plan.marker)
    path = f"/apis/helm.toolkit.fluxcd.io/v2/namespaces/{plan.namespace}/helmreleases/{plan.release}"
    # Repeat the read-only checks so a replacement between the separate resource reads is not accepted.
    for _ in range(2):
        if not _namespace(plan, client, plan.namespace_uid) or not _pinned(plan, plan, client, origin):
            raise Blocked("命名空间或固定来源未通过核验，未纳管")
        row = client.get(path) or {}
        state = _state(plan, row, operation_id, origin=origin)
        if (state.status != "succeeded" or not state.receipt or state.receipt.spec_digest != plan.spec_digest[7:]
                or not _resource_version(_map(row.get("metadata")).get("resourceVersion"))):
            raise Blocked("现有发布的身份、修订、规格或就绪状态未通过核验，未纳管")
    return Outcome("succeeded", f"只读核验通过，已纳管当前版本。{state.result}", state.receipt)


def patch_body(plan: HelmPlan, operation_id: str, version: object, spec: Object,
               origin: HelmOrigin | None = None, annotations: object = None) -> list[Object]:
    old = plan.current
    if (not old or not _resource_version(version) or not _managed_spec(plan, old.repository, spec)
            or not re.fullmatch(UID_PATTERN, operation_id) or operation_id == old.operation_id):
        raise Blocked("发布修订或批准内容无效")
    marker = origin.marker if origin and old.operation_id == origin.operation_id else old.operation_id
    checks: list[Object] = [
        {"op": "test", "path": "/metadata/uid", "value": old.release_uid},
        {"op": "test", "path": "/metadata/resourceVersion", "value": version},
        {"op": "test", "path": "/metadata/generation", "value": old.generation},
    ]
    if marker is not None:
        checks.append({"op": "test", "path": _MARKER_PATH, "value": marker})
        stamp = {"op": "replace", "path": _MARKER_PATH, "value": operation_id}
    elif annotations is not None:
        if not _marker_matches({"annotations": annotations}, None):
            raise Blocked("原标记已变化")
        checks.append({"op": "test", "path": "/metadata/annotations", "value": annotations})
        stamp = {"op": "add", "path": _MARKER_PATH, "value": operation_id}
    else:
        # Absent JSON members cannot be tested with null. resourceVersion pins the read snapshot.
        stamp = {"op": "add", "path": "/metadata/annotations", "value": {MARKER: operation_id}}
    return [*checks, {"op": "test", "path": "/spec", "value": spec},
        {"op": "replace", "path": "/spec/chartRef/name", "value": plan.repository},
        stamp,
    ]


def run(plan: HelmPlan, client: Client, operation_id: str, *, check: bool, verified_spec: str = "",
        origin: HelmOrigin | None = None) -> Outcome:
    old = plan.current
    if origin and (not old or old.release_uid != origin.release_uid
                   or not _namespace(plan, client, origin.namespace_uid)):
        raise Blocked("原纳管范围已变化")
    if not _pinned(plan, plan, client, origin):
        if check:
            return Outcome("unknown", "无法核实软件包来源和固定摘要")
        raise Blocked("受信软件包尚未就绪、已替换或与批准摘要不符")
    path = f"/apis/helm.toolkit.fluxcd.io/v2/namespaces/{plan.namespace}/helmreleases"
    target = f"{path}/{plan.release}"
    current = client.get(target)
    if check:
        return _state(plan, current or {}, operation_id)
    if old:
        state = _state(plan, current or {}, old.operation_id, prior=True, origin=origin)
        if (not current or state.status != "succeeded" or not state.receipt
                or state.receipt.spec_digest != verified_spec or not _pinned(plan, old, client, origin)):
            raise Blocked("当前发布或原来源与已核验记录不符，未提交变更")
        meta = _map(current.get("metadata"))
        body = patch_body(plan, operation_id, meta.get("resourceVersion"), _map(current["spec"]),
                          origin, meta.get("annotations"))
        response = client.patch(target, body)
    else:
        if current is not None:
            raise Blocked("同名发布已存在，禁止覆盖")
        response = client.create(path, document(plan, operation_id))
    receipt = _receipt(plan, response, operation_id, prior=False)
    if receipt is None:
        return Outcome("unknown", "发布回执身份未确认，请核对原工单")
    return Outcome("running", "变更已受理，等待核对实际发布结果", receipt)
