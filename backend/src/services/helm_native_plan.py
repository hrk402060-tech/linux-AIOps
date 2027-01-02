"""Bind the offered action to exact Helm inputs, current live release and bounded manifest."""
from hashlib import sha256
import json
from typing import Any

from src.services.helm_native_catalog import Change
from src.services.helm_native_cli import Helm
from src.services.kubernetes_delivery_types import Blocked
from src.services.kubernetes_helm import load_documents, summarize

Plan = dict[str, Any]


def digest(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def manifest_hash(value: bytes) -> str:
    return sha256(value.rstrip(b"\n")).hexdigest()


def check_workload(item: dict[str, Any]) -> None:
    if item["kind"] not in {"Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob"}:
        return
    spec = item["spec"]
    if item["kind"] == "CronJob":
        spec = spec["jobTemplate"]["spec"]
    pod = spec["template"]["spec"]
    if (not isinstance(pod, dict) or pod.get("serviceAccountName", "default") != "default"
            or pod.get("automountServiceAccountToken", True) is not False
            or set(pod) & {"serviceAccount", "nodeName", "ephemeralContainers"}
            or any(pod.get(flag) for flag in ("hostNetwork", "hostPID", "hostIPC"))
            or any(set(vol) - {"name", "emptyDir", "configMap", "persistentVolumeClaim"}
                   for vol in pod.get("volumes", []))):
        raise Blocked("工作负载不能接入主机、专用身份或凭据卷，须禁用令牌自动挂载")
    for container in pod["containers"] + pod.get("initContainers", []):
        context = container.get("securityContext", {})
        if (context.get("privileged") or context.get("allowPrivilegeEscalation")
                or context.get("capabilities", {}).get("add") or any(p.get("hostPort") for p in container.get("ports", []))
                or any("secretRef" in src for src in container.get("envFrom", []))
                or any("secretKeyRef" in env.get("valueFrom", {}) for env in container.get("env", []))):
            raise Blocked("工作负载包含不允许的特权、主机端口或凭据引用")


def inspect(manifest: bytes, namespace: str) -> list[dict[str, str]]:
    resources = summarize(manifest, namespace)
    for item in load_documents(manifest):
        if not isinstance(item, dict):
            continue
        if "helm.sh/resource-policy" in item["metadata"].get("annotations", {}):
            raise Blocked("不允许跳过卸载的保留资源")
        check_workload(item)
    return [resource.model_dump() for resource in resources]


def marker(plan: Plan, operation: str) -> str:
    return f"Rollback to {plan['revision']}" if plan["mode"] == "rollback" else f"linux-ops:{operation}"


def matches(row: Plan, plan: Plan, operation: str, manifest: bytes) -> bool:
    return (row["revision"] == plan["current_revision"] + 1 and row["version"] == plan["version"]
            and row["description"] == marker(plan, operation) and plan["manifest_digest"] == manifest_hash(manifest))


def owned(cli: Helm, row: Plan, records: dict[int, tuple[str, Plan]]) -> tuple[str, Plan, bytes]:
    revision = row["revision"]
    record = records.get(revision)
    if not record:
        raise Blocked("该修订没有可核验的原生 Helm 工单")
    operation, plan = record
    manifest = cli.manifest(revision)
    if not matches(row, plan, operation, manifest):
        raise Blocked("发布或清单已被修改，不能接管同名发布")
    inspect(manifest, cli.target.namespace)
    return operation, plan, manifest


def prepare(cli: Helm, change: Change, records: dict[int, tuple[str, Plan]]) -> Plan:
    history = cli.history()
    current = history[-1] if history else None
    if (change.mode == "install") != (current is None) or (current and current["status"] != "deployed"):
        raise Blocked("当前发布状态不支持此操作，请刷新核对")
    result: Plan = dict(target=cli.target.id, namespace=cli.target.namespace, release=cli.target.release,
                        chart=cli.target.chart, mode=change.mode, current_revision=current["revision"] if current else 0,
                        binding=cli.binding, values_digest=sha256(change.inputs()).hexdigest(),
                        history_digest=digest(history), revision=change.revision)
    if current:
        operation, source, manifest = owned(cli, current, records)
        result.update(previous=operation, current_version=source["version"], version=source["version"],
                      chart_digest=source["chart_digest"])
    if change.mode in {"install", "upgrade"}:
        manifest = cli.render(change)
        result.update(version=change.version, chart_digest=cli.target.package(change.version or "").digest)
    if change.mode == "rollback":
        old = next((row for row in history[:-1] if row["revision"] == change.revision), None)
        if not old or old["status"] != "superseded":
            raise Blocked("回退修订不是有效的历史发布")
        original, source, manifest = owned(cli, old, records)
        result.update(version=source["version"], chart_digest=source["chart_digest"], rollback_operation=original)
        if cli.target.package(source["version"]).digest != source["chart_digest"]:
            raise Blocked("回退版本已不在受信目录")
    result.update(resources=inspect(manifest, cli.target.namespace), manifest_digest=manifest_hash(manifest))
    return result


def confirmed(cli: Helm, plan: Plan, operation: str) -> bool:
    records = cli.history()
    if plan["mode"] == "uninstall":
        return not records
    if not records or records[-1]["status"] != "deployed":
        return False
    return matches(records[-1], plan, operation, cli.manifest(int(records[-1]["revision"])))
