"""A bounded, resource-specific transport for approved delivery plans."""
import http.client
import json
import re
import ssl
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

from src.config import Settings
from src.services.kubernetes_cluster_authorization import verify_identity
from src.services.kubernetes_cluster_target_policy import KubernetesTargetPolicy
from src.services.kubernetes_cluster_transport import (
    RequestBudget, _PinnedHTTPSConnection, _read_body, _resolve_addresses,
)
from src.services import kubernetes_delivery_flux as flux
from src.services.kubernetes_delivery_types import ActionPlan, Blocked, HelmOrigin, Object
from src.services.kubernetes_kubeconfig import KubernetesClusterError, ParsedKubeconfig

_RESOURCE = r"[a-z0-9][a-z0-9.-]{0,252}"
_BASE = rf"/apis/(?:velero.io/v1|helm.toolkit.fluxcd.io/v2|source.toolkit.fluxcd.io/v1|cluster.x-k8s.io/v1beta2)/namespaces/{_RESOURCE}/"
_READ = re.compile(
    rf"(?:/api/v1/namespaces/{_RESOURCE}(?:/persistentvolumeclaims\?limit=257)?|"
    rf"{_BASE}(?:(?:backups|restores|helmreleases|ocirepositories|clusters|"
    rf"backupstoragelocations)/{_RESOURCE}|machines\?labelSelector=cluster.x-k8s.io%2Fcluster-name%3D{_RESOURCE}))"
)


class Uncertain(Exception):
    """The provider gave no conclusive evidence. Never replay a mutation."""


def read_local(root: Path, relative: str, limit: int) -> bytes:
    base = root.resolve(strict=True)
    path = (base / relative).resolve(strict=True)
    if not base.is_absolute() or not path.is_relative_to(base) or not path.is_file():
        raise ValueError("未配置执行文件")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if not raw or len(raw) > limit:
        raise ValueError("执行文件大小无效")
    return raw


class DeliveryClient:
    def __init__(self, plan: ActionPlan, settings: Settings, ca: bytes, *, check: bool,
                 operation_id: str = "", origin: HelmOrigin | None = None) -> None:
        root = Path(settings.kubernetes_delivery_root)
        token = read_local(root, f"{plan.identity}/token", 16_384).decode("ascii").strip()
        if not re.fullmatch(r"[a-zA-Z0-9._~-]{1,16384}", token):
            raise Blocked("专用执行身份不可用")
        policy = KubernetesTargetPolicy.from_settings(settings)
        self.budget = RequestBudget(monotonic() + 18, policy=policy, response_limit=2**20, total_limit=4 * 2**20)
        self.parsed = ParsedKubeconfig(plan.endpoint, "delivery", "token", "", ca.decode("ascii"),
                                       token, None, None, None, None)
        self.check, self.wrote = check or plan.action == "helm_adopt", False
        self.plan = plan
        self.operation_id = operation_id
        self.origin = origin
        self._prior_meta: Object | None = None
        expected = f"system:serviceaccount:{plan.namespace}:linux-ops-{plan.identity}"
        if verify_identity(self.parsed, self.budget) != expected:
            raise Blocked("专用执行身份与变更方案不匹配")

    def get(self, path: str) -> Object | None:
        if not _READ.fullmatch(path) or ".." in path:
            raise Blocked("不支持该资源读取")
        result = self._send("GET", path, None)
        if isinstance(self.plan, flux.HelmPlan) and path.endswith(f"/helmreleases/{self.plan.release}"):
            meta = result.get("metadata") if result else None
            self._prior_meta = meta if isinstance(meta, dict) else None
        return result

    def create(self, path: str, body: Object) -> Object:
        ns = self.plan.namespace
        routes = {"backup": f"/apis/velero.io/v1/namespaces/{ns}/backups",
                  "restore": f"/apis/velero.io/v1/namespaces/{ns}/restores",
                  "helm": f"/apis/helm.toolkit.fluxcd.io/v2/namespaces/{ns}/helmreleases"}
        if path != routes.get(self.plan.action):
            raise Blocked("操作与变更方案不匹配")
        if self.plan.action == "helm" and (
            not isinstance(self.plan, flux.HelmPlan) or self.plan.current or not self.operation_id
            or flux.spec_digest(body) != flux.spec_digest(flux.document(self.plan, self.operation_id))
        ):
            raise Blocked("仅允许新建指定 Helm 发布")
        result = self._send("POST", path + "?fieldValidation=Strict", body)
        if result is None:
            raise Uncertain
        return result

    def patch(self, path: str, body: list[Object]) -> Object:
        ns = self.plan.namespace
        target = getattr(self.plan, "capi_cluster", None)
        if isinstance(self.plan, flux.HelmPlan):
            self._check_release_patch(path, body, self.plan)
        elif self.plan.action not in {"scale", "upgrade"} or not target or (
            path != f"/apis/cluster.x-k8s.io/v1beta2/namespaces/{ns}/clusters/{target}"
        ):
            raise Blocked("操作与集群计划不匹配")
        result = self._send("PATCH", path, body)
        if result is None:
            raise Uncertain
        return result

    def _check_release_patch(self, path: str, body: list[Object], plan: flux.HelmPlan) -> None:
        target = f"/apis/helm.toolkit.fluxcd.io/v2/namespaces/{plan.namespace}/helmreleases/{plan.release}"
        if path != target or len(body) not in (6, 7) or not all(isinstance(item, dict) for item in body):
            raise Blocked("仅允许更新指定 Helm 发布")
        spec = body[-3].get("value")
        if not isinstance(spec, dict):
            raise Blocked("需要核验原发布规格")
        origin = getattr(self, "origin", None)
        meta = getattr(self, "_prior_meta", None)
        if origin and (not meta or meta.get("resourceVersion") != body[1].get("value")):
            raise Blocked("缺少原发布的只读核验")
        expected = flux.patch_body(plan, self.operation_id, body[1].get("value"), spec, origin,
                                   meta.get("annotations") if meta else None)
        if flux.spec_digest({"patch": body}) != flux.spec_digest({"patch": expected}):
            raise Blocked("禁止修改未经审批的发布字段")

    def _send(self, method: str, path: str, body: Object | list[Object] | None) -> Object | None:
        if isinstance(self.plan, flux.HelmAdoptionPlan):
            ns = self.plan.namespace
            if method != "GET" or body is not None or path not in {
                f"/api/v1/namespaces/{ns}",
                f"/apis/source.toolkit.fluxcd.io/v1/namespaces/{ns}/ocirepositories/{self.plan.repository}",
                f"/apis/helm.toolkit.fluxcd.io/v2/namespaces/{ns}/helmreleases/{self.plan.release}",
            }:
                raise Blocked("纳管仅允许读取受信清单指定的三个对象")
        if method != "GET" and (self.check or self.wrote):
            raise Uncertain
        url = urlsplit(self.parsed.endpoint)
        host, port = url.hostname or "", url.port or 443
        budget = self.budget
        ip = _resolve_addresses(host, port, budget)[0]
        ctx = ssl.create_default_context(cadata=self.parsed.ca_pem)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        conn = _PinnedHTTPSConnection(host, port, ip, budget, ctx)
        headers = {"Accept": "application/json", "Accept-Encoding": "identity",
                   "Authorization": f"Bearer {self.parsed.token}"}
        content = None
        if body is not None:
            content = json.dumps(body, separators=(",", ":"), allow_nan=False).encode("utf-8")
            headers["Content-Type"] = "application/json-patch+json" if method == "PATCH" else "application/json"
        try:
            budget.remaining()
            self.wrote = self.wrote or method != "GET"
            conn.request(method, path, content, headers)
            response = conn.getresponse()
            if method == "GET" and response.status == 404:
                return None
            if response.status in {400, 401, 403, 404, 405, 409, 422}:
                raise Blocked(f"管理端拒绝操作（HTTP {response.status}），请核对授权和资源状态")
            if response.status not in {200, 201, 202}:
                raise Uncertain
            data = json.loads(_read_body(response, budget))
            if not isinstance(data, dict):
                raise Uncertain
            return data
        except (OSError, http.client.HTTPException, ValueError, KubernetesClusterError) as exc:
            raise Uncertain from exc
        finally:
            conn.close()
