"""Read only operator-pinned releases and package bytes. Never accept a URL or path from an API caller."""
from hashlib import sha256
import http.client
import json
from pathlib import Path
import re
from time import monotonic
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from src.config import Settings
from src.models.kubernetes_cluster import KubernetesCluster
from src.services.kubernetes_delivery import _unique
from src.services.kubernetes_delivery_client import read_local
from src.services.kubernetes_delivery_flux_plan import Digest, UID, Version
from src.services.kubernetes_delivery_types import Blocked, Name
from src.services.kubernetes_helm import MAX_CHART_BYTES, load_documents
from src.services.kubernetes_kubeconfig import normalize_endpoint


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Package(Strict):
    version: Version
    digest: Digest
    file: str | None = Field(None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,180}\.tgz$")
    url: str | None = Field(None, max_length=512)

    @model_validator(mode="after")
    def validate_source(self) -> Self:
        if (self.file is None) == (self.url is None):
            raise ValueError("每版需要一个固定来源")
        if self.url is not None and not re.fullmatch(
            r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?/[a-zA-Z0-9_./+-]+\.tgz", self.url,
        ):
            raise ValueError("仅允许固定的 HTTPS 仓库包地址")
        return self


class Target(Strict):
    id: Name
    cluster_id: Name
    endpoint: str
    identity: Name
    namespace: Name
    namespace_uid: UID
    release: Annotated[Name, Field(max_length=53)]
    chart: Name
    writable: bool = False
    versions: list[Package] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def validate_target(self) -> Self:
        if self.id == "requests":
            raise ValueError("该目标编号为保留字段")
        if self.namespace.startswith("kube-") or self.namespace in {"default", "flux-system"}:
            raise ValueError("不允许系统空间")
        if len({item.version for item in self.versions}) != len(self.versions):
            raise ValueError("同一目标版本重复")
        return self

    def public(self) -> dict[str, object]:
        return {**self.model_dump(exclude={"versions", "endpoint", "cluster_id", "identity", "namespace_uid"}),
                "versions": [{"version": item.version, "digest": item.digest,
                              "source": "local" if item.file else "repository"} for item in self.versions]}

    def package(self, version: str) -> Package:
        for item in self.versions:
            if item.version == version:
                return item
        raise Blocked("Chart 版本不在授权目录")


class Change(Strict):
    expected_revision: int = Field(gt=0, lt=2**31)
    target: Name
    mode: Literal["install", "upgrade", "rollback", "uninstall"]
    version: Version | None = None
    revision: int | None = Field(None, gt=0, lt=2**31)
    values: str = Field(default="", max_length=32768)

    @model_validator(mode="after")
    def validate_action(self) -> Self:
        package = self.mode in {"install", "upgrade"}
        if (package != bool(self.version) or (self.mode == "rollback") != bool(self.revision)
                or (not package and self.values)):
            raise ValueError("操作参数不匹配")
        return self

    def inputs(self) -> bytes:
        docs = load_documents(self.values.encode() if self.values.strip() else b"{}")
        if len(docs) != 1 or not isinstance(docs[0], dict):
            raise Blocked("values 必须是单个 YAML 或 JSON 对象")
        return json.dumps(docs[0], sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def catalog(settings: Settings, cluster: KubernetesCluster) -> dict[str, Target]:
    if not settings.kubernetes_delivery_root:
        return {}
    root = Path(settings.kubernetes_delivery_root)
    if not root.is_absolute():
        raise Blocked("受信目录配置错误")
    if not (root / "helm-charts.json").exists():
        return {}
    raw = read_local(root, "helm-charts.json", 262144)
    entries = TypeAdapter(Annotated[list[Target], Field(max_length=64)]).validate_python(
        json.loads(raw, object_pairs_hook=_unique),
    )
    targets = [item for item in entries if item.cluster_id == cluster.id]
    if (len({item.id for item in targets}) != len(targets)
            or len({(item.namespace, item.release) for item in targets}) != len(targets)
            or any(normalize_endpoint(item.endpoint) != cluster.endpoint for item in targets)):
        raise Blocked("受信 Helm 目标重复或与登记的 API 地址不符")
    return {item.id: item for item in targets}


def download(url: str) -> bytes:
    parsed = urlsplit(url)
    connection = http.client.HTTPSConnection(parsed.hostname or "", parsed.port or 443, timeout=6)
    try:
        deadline = monotonic() + 15
        connection.request("GET", parsed.path, headers={"Accept-Encoding": "identity"})
        response = connection.getresponse()
        if response.status != 200 or response.getheader("Content-Encoding", "identity") != "identity":
            raise Blocked("固定仓库包不可读取，不接受重定向")
        output = bytearray()
        while len(output) <= MAX_CHART_BYTES and monotonic() < deadline:
            chunk = response.read1(65536)
            if not chunk:
                return bytes(output)
            output.extend(chunk)
        raise Blocked("仓库包超时或超过大小限制")
    finally:
        connection.close()


def package_bytes(root: Path, package: Package) -> bytes:
    data = read_local(root, package.file, MAX_CHART_BYTES) if package.file else download(package.url or "")
    if not data or len(data) > MAX_CHART_BYTES or "sha256:" + sha256(data).hexdigest() != package.digest:
        raise Blocked("Chart 文件大小或摘要与受信目录不符")
    return data
