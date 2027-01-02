"""Isolate Helm from the worker's environment and bind it to the same endpoint used for identity checks."""
from base64 import b64encode
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryFile
from time import monotonic
from urllib.parse import urlsplit

from src.config import Settings
from src.services.helm_native_catalog import Change, Target, package_bytes
from src.services.kubernetes_cluster_authorization import verify_identity
from src.services.kubernetes_cluster_target_policy import KubernetesTargetPolicy
from src.services.kubernetes_cluster_transport import RequestBudget, _request_json, _resolve_addresses
from src.services.kubernetes_delivery_client import read_local
from src.services.kubernetes_delivery_types import Blocked
from src.services.kubernetes_helm import MAX_MANIFEST_BYTES, load_documents
from src.services.kubernetes_kubeconfig import ParsedKubeconfig, normalize_endpoint


def namespace_uid(identity: ParsedKubeconfig, namespace: str, budget: RequestBudget) -> str:
    value, _ = _request_json(identity, f"/api/v1/namespaces/{namespace}", budget)
    meta, status = value.get("metadata"), value.get("status")
    if (value.get("kind") != "Namespace" or not isinstance(meta, dict) or meta.get("name") != namespace
            or meta.get("deletionTimestamp") or not isinstance(status, dict) or status.get("phase") != "Active"):
        raise Blocked("命名空间不在活动状态")
    return str(meta.get("uid", ""))


def private_file(path: Path, value: bytes) -> None:
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as output:
        output.write(value)


def guard(digest: str) -> list[str]:
    return ["--post-renderer", sys.executable, "--post-renderer-args",
            str(Path(__file__).with_name("helm_native_guard.py").resolve()), "--post-renderer-args", digest]


@dataclass
class Helm:
    settings: Settings
    target: Target
    folder: Path

    def __post_init__(self) -> None:
        self.root = Path(self.settings.kubernetes_delivery_root)
        self.deadline = monotonic() + 45
        self.ca = read_local(self.root, f"{self.target.identity}/ca.crt", 65536)
        self.policy = KubernetesTargetPolicy.from_settings(self.settings)
        # Disabling future writes must not prevent a read-only reconciliation of earlier writes.
        policy = self.target.model_dump_json(exclude={"writable"})
        self.binding = sha256(policy.encode() + b"\0" + self.ca).hexdigest()

    def connect(self) -> None:
        target = self.target
        endpoint = urlsplit(normalize_endpoint(target.endpoint))
        budget = RequestBudget(deadline=min(self.deadline, monotonic() + 12), policy=self.policy)
        host, port = endpoint.hostname or "", endpoint.port or 443
        ip = _resolve_addresses(host, port, budget)[0]
        server = f"https://[{ip}]:{port}" if ":" in ip else f"https://{ip}:{port}"
        token = read_local(self.root, f"{target.identity}/token", 16384).decode("ascii").strip()
        if not re.fullmatch(r"[A-Za-z0-9._~-]+", token):
            raise Blocked("专用身份格式无效")
        # Require one pinned literal address for identity, namespace and every Helm command.
        if host != ip:
            raise Blocked("原生 Helm 仅支持已登记的固定 IP 地址及对应的 TLS 证书")
        parsed = ParsedKubeconfig(server, "native", "token", "", self.ca.decode("ascii"), token, None, None, None, None)
        if verify_identity(parsed, budget) != f"system:serviceaccount:{target.namespace}:linux-ops-{target.identity}":
            raise Blocked("Helm 专用执行身份不符")
        if namespace_uid(parsed, target.namespace, budget) != target.namespace_uid:
            raise Blocked("命名空间身份已变化")
        config = {
            "apiVersion": "v1", "kind": "Config", "current-context": "native",
            "clusters": [{"name": "target", "cluster": {"server": server,
                          "certificate-authority-data": b64encode(self.ca).decode()}}],
            "users": [{"name": "agent", "user": {"token": token}}],
            "contexts": [{"name": "native", "context": {"cluster": "target", "user": "agent",
                                                        "namespace": target.namespace}}],
        }
        private_file(self.folder / "config", json.dumps(config).encode())

    def run(self, directory: Path, args: list[str], *, online: bool = False) -> bytes:
        runtime = {"PATH": os.environ.get("PATH", ""), "HOME": str(directory), "HELM_DRIVER": "secret",
                   "KUBECONFIG": str(directory / ("config" if online else "offline"))}
        command = [self.settings.kubernetes_helm_binary, *args, "--namespace", self.target.namespace]
        if monotonic() >= self.deadline:
            raise TimeoutError
        # No inherited plugins, cached credentials, proxy, arbitrary argv or shell. Avoid returning Helm NOTES.
        with TemporaryFile(dir=directory) as result:
            subprocess.run(command, env=runtime, cwd=directory, stdout=result, stderr=subprocess.DEVNULL,
                           timeout=min(32, max(0.1, self.deadline - monotonic())), check=True)
            result.seek(0)
            data = result.read(MAX_MANIFEST_BYTES + 1)
            if len(data) > MAX_MANIFEST_BYTES:
                raise Blocked("Helm 返回内容超过上限")
            return data

    def render(self, change: Change) -> bytes:
        package = self.target.package(change.version or "")
        private_file(self.folder / "chart.tgz", package_bytes(self.root, package))
        private_file(self.folder / "values.json", change.inputs())
        docs = load_documents(self.run(self.folder, ["show", "chart", "./chart.tgz"]))
        if (len(docs) != 1 or not isinstance(docs[0], dict)
                or docs[0].get("name") != self.target.chart or docs[0].get("version") != package.version):
            raise Blocked("Chart 包名称或版本不匹配")
        args = ["template", self.target.release, "./chart.tgz", "-f", "values.json", "--include-crds", "--skip-tests"]
        return self.run(self.folder, args + (["--is-upgrade"] if change.mode == "upgrade" else []))

    def write(self, change: Change, digest: str, operation: str) -> None:
        args = [change.mode, self.target.release]
        if change.mode in {"install", "upgrade"}:
            args.extend(["./chart.tgz", "-f", "values.json", "--description", f"linux-ops:{operation}",
                         "--skip-crds", *guard(digest)])
            if change.mode == "upgrade":
                args.extend(["--reset-values", "--history-max", "100"])
        elif change.mode == "rollback":
            args.extend([str(change.revision), "--history-max", "100"])
        self.run(self.folder, args + ["--no-hooks", "--timeout", "25s", "--wait"], online=True)

    def manifest(self, revision: int) -> bytes:
        args = ["get", "manifest", self.target.release, "--revision", str(revision)]
        return self.run(self.folder, args, online=True)

    def history(self) -> list[dict[str, object]]:
        release = self.target.release
        rows = json.loads(self.run(self.folder, ["list", "--all", "--filter", f"^{release}$", "-o", "json"],
                                   online=True))
        if rows == []:
            return []
        if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
                or rows[0].get("name") != release or rows[0].get("namespace") != self.target.namespace):
            raise Blocked("Helm 发布归属不符")
        records = json.loads(self.run(self.folder, ["history", release, "--max", "100", "-o", "json"], online=True))
        status = json.loads(self.run(self.folder, ["status", release, "-o", "json"], online=True))
        if not isinstance(records, list) or not 1 <= len(records) <= 100 or not isinstance(status, dict):
            raise Blocked("无法核对 Helm 发布历史")
        result = [self._entry(row) for row in records]
        last = result[-1]
        if (status.get("name") != release or status.get("namespace") != self.target.namespace
                or status.get("version") != last["revision"] or rows[0].get("revision") != str(last["revision"])
                or rows[0].get("status") != last["status"] or rows[0].get("chart") != records[-1]["chart"]
                or not isinstance(status.get("info"), dict) or status["info"].get("status") != last["status"]
                or any(a["revision"] >= b["revision"] for a, b in zip(result, result[1:]))):
            raise Blocked("Helm 状态与历史不符，请刷新核对")
        return result

    def _entry(self, row: object) -> dict[str, object]:
        if (not isinstance(row, dict) or type(row.get("revision")) is not int or row["revision"] < 1
                or not isinstance(row.get("chart"), str) or not row["chart"].startswith(self.target.chart + "-")
                or row.get("status") not in {"superseded", "deployed", "failed", "uninstalled", "uninstalling",
                                             "pending-install", "pending-upgrade", "pending-rollback", "unknown"}):
            raise Blocked("发布历史与授权 Chart 不匹配")
        version = row["chart"][len(self.target.chart) + 1:]
        if not re.fullmatch(r"\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?", version):
            raise Blocked("发布历史版本无效")
        return {"revision": row["revision"], "version": version, "status": row["status"],
                "description": row.get("description")}
