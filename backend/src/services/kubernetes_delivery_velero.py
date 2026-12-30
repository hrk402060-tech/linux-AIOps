"""Namespace-scoped Velero backups and non-overwriting isolated restores."""
from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import Field, model_validator

from src.services.kubernetes_delivery_types import ActionPlan, Blocked, Client, MARKER, Name, Object, Outcome

Uid = Annotated[str, Field(pattern=r"^[a-f0-9-]{36}$")]
EXCLUDED = ["secrets", "serviceaccounts", "roles.rbac.authorization.k8s.io",
            "rolebindings.rbac.authorization.k8s.io", "events", "events.events.k8s.io"]


class StoragePlan(ActionPlan):
    source: Name
    storage: Name
    storage_uid: Uid
    expected_volumes: int = Field(ge=0, le=256)

    @model_validator(mode="after")
    def validate_scope(self) -> "StoragePlan":
        if self.source.startswith("kube-") or self.source in {"default", self.namespace}:
            raise ValueError("仅支持独立业务命名空间")
        if self.endpoint != self.cluster_endpoint:
            raise ValueError("请在目标集群登记备份存储")
        return self


class BackupPlan(StoragePlan):
    action: Literal["backup"]
    source_uid: Uid
    ttl_hours: int = Field(ge=1, le=8760, default=720)

    def summary(self) -> str:
        return (f"备份 {self.source} 至 {self.storage}，预期卷快照 {self.expected_volumes} 个，"
                f"保留 {self.ttl_hours} 小时。不含密钥、身份及授权。")


class RestorePlan(StoragePlan):
    action: Literal["restore"]
    backup: Name
    backup_uid: Uid
    target: Name

    @model_validator(mode="after")
    def isolated_target(self) -> "RestorePlan":
        if not self.target.startswith("restore-") or self.target in {self.source, self.namespace}:
            raise ValueError("恢复目标必须为独立新命名空间")
        return self

    def summary(self) -> str:
        return (f"从 {self.storage} 的 {self.backup} 恢复 {self.source} 至空目标 {self.target}，"
                f"预期卷 {self.expected_volumes} 个。不覆盖现有对象。")


def _map(value: object) -> Object:
    return value if isinstance(value, dict) else {}


def _uid(record: Object) -> object:
    return _map(record.get("metadata")).get("uid")


def _good_backup(record: Object, plan: StoragePlan) -> bool:
    spec, status = _map(record.get("spec")), _map(record.get("status"))
    progress = _map(status.get("progress"))
    count = progress.get("itemsBackedUp")
    try:
        expiry = datetime.fromisoformat(str(status.get("expiration")))
        if expiry.tzinfo is None or expiry <= datetime.now(timezone.utc):
            return False
    except ValueError:
        return False
    return (
        bool(_uid(record)) and not _map(record.get("metadata")).get("deletionTimestamp")
        and spec.get("includedNamespaces") == [plan.source] and spec.get("storageLocation") == plan.storage
        and spec.get("includeClusterResources") is False
        and isinstance(spec.get("excludedResources"), list) and all(k in spec["excludedResources"] for k in EXCLUDED)
        and status.get("phase") == "Completed" and bool(status.get("completionTimestamp"))
        and not status.get("warnings") and not status.get("errors")
        and isinstance(count, int) and count > 0 and count == progress.get("totalItems")
        and status.get("volumeSnapshotsAttempted", 0) == plan.expected_volumes
        and status.get("volumeSnapshotsCompleted", 0) == plan.expected_volumes
    )


def _spec(plan: BackupPlan | RestorePlan, client: Client, root: str) -> Object:
    location = client.get(f"{root}/backupstoragelocations/{plan.storage}") or {}
    if (_uid(location) != plan.storage_uid or _map(location.get("status")).get("phase") != "Available"
            or _map(location.get("metadata")).get("deletionTimestamp")):
        raise Blocked("备份存储不可用或已替换")
    base: Object = {"includedNamespaces": [plan.source], "includeClusterResources": False,
                    "excludedResources": EXCLUDED}
    if isinstance(plan, BackupPlan):
        namespace = client.get("/api/v1/namespaces/" + plan.source) or {}
        if _uid(namespace) != plan.source_uid or _map(namespace.get("metadata")).get("deletionTimestamp"):
            raise Blocked("来源命名空间已变化")
        return {**base, "storageLocation": plan.storage, "ttl": f"{plan.ttl_hours}h0m0s",
                "snapshotVolumes": plan.expected_volumes > 0, "defaultVolumesToFsBackup": False}
    backup = client.get(f"{root}/backups/{plan.backup}") or {}
    if _uid(backup) != plan.backup_uid or not _good_backup(backup, plan):
        raise Blocked("备份未完成、已过期、已更换或卷覆盖与方案不符")
    if client.get("/api/v1/namespaces/" + plan.target) is not None:
        raise Blocked("恢复目标已存在，禁止覆盖")
    return {**base, "backupName": plan.backup, "namespaceMapping": {plan.source: plan.target},
            "restorePVs": plan.expected_volumes > 0, "existingResourcePolicy": "none"}


def _restored(plan: RestorePlan, client: Client, row: Object) -> Outcome:
    spec, state = _map(row.get("spec")), _map(row.get("status"))
    progress = _map(state.get("progress"))
    count = progress.get("itemsRestored")
    root = f"/apis/velero.io/v1/namespaces/{plan.namespace}"
    backup = client.get(f"{root}/backups/{plan.backup}") or {}
    storage = client.get(f"{root}/backupstoragelocations/{plan.storage}") or {}
    if (_uid(backup) != plan.backup_uid or _uid(storage) != plan.storage_uid
            or not _good_backup(backup, plan)):
        return Outcome("unknown", "恢复来源或备份存储与工单不匹配")
    if (spec.get("backupName") != plan.backup or spec.get("namespaceMapping") != {plan.source: plan.target}
            or spec.get("includedNamespaces") != [plan.source] or spec.get("includeClusterResources") is not False
            or spec.get("existingResourcePolicy") != "none"
            or not state.get("completionTimestamp") or state.get("warnings") or state.get("errors")
            or not isinstance(count, int) or count <= 0 or count != progress.get("totalItems")):
        return Outcome("unknown", "恢复条数、来源、警告或错误需要核实")
    target = client.get("/api/v1/namespaces/" + plan.target) or {}
    if _map(target.get("status")).get("phase") != "Active":
        return Outcome("unknown", "尚未确认恢复命名空间可用")
    pvcs = client.get(f"/api/v1/namespaces/{plan.target}/persistentvolumeclaims?limit=257") or {}
    items = pvcs.get("items")
    if (not isinstance(items, list) or len(items) != plan.expected_volumes
            or _map(pvcs.get("metadata")).get("continue")
            or any(_map(_map(item).get("status")).get("phase") != "Bound" for item in items)):
        return Outcome("unknown", "恢复卷数量或绑定状态尚未核实")
    return Outcome("succeeded", f"已恢复 {count} 项至 {plan.target}，确认绑定卷 {len(items)} 个")


def run(plan: BackupPlan | RestorePlan, client: Client, operation_id: str, *, check: bool) -> Outcome:
    kind = "Backup" if isinstance(plan, BackupPlan) else "Restore"
    root = f"/apis/velero.io/v1/namespaces/{plan.namespace}"
    path = f"{root}/{kind.lower()}s"
    name = "ops-" + operation_id
    if not check:
        payload: Object = {"apiVersion": "velero.io/v1", "kind": kind, "spec": _spec(plan, client, root),
                           "metadata": {"name": name, "namespace": plan.namespace,
                                        "annotations": {MARKER: operation_id}}}
        row = client.create(path, payload)
    else:
        row = client.get(f"{path}/{name}") or {}
    meta, state = _map(row.get("metadata")), _map(row.get("status"))
    if (row.get("kind") != kind or meta.get("name") != name or meta.get("namespace") != plan.namespace
            or _map(meta.get("annotations")).get(MARKER) != operation_id or meta.get("deletionTimestamp")):
        return Outcome("unknown", "未找到与本工单一致的备份或恢复记录")
    phase = state.get("phase")
    if phase in {"Failed", "FailedValidation", "PartiallyFailed", "Deleting"}:
        return Outcome("failed", f"{name} 未完整完成，请核实 Velero 事件")
    if phase != "Completed":
        return Outcome("running", f"{name} 已提交，等待 Velero 完成")
    if isinstance(plan, RestorePlan):
        return _restored(plan, client, row)
    if not _good_backup(row, plan):
        return Outcome("unknown", "备份完成标志与备份范围、卷快照或有效期不一致")
    return Outcome("succeeded", f"备份 {name}，UID {_uid(row)}，已确认 {plan.expected_volumes} 个卷快照")
