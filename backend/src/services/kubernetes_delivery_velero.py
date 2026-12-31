"""Namespace-scoped Velero backups and non-overwriting isolated restores."""
from datetime import datetime, timezone

from src.services.kubernetes_delivery_scope import BackupPlan, RestorePlan
from src.services.kubernetes_delivery_types import Blocked, Client, MARKER, Object, Outcome

EXCLUDED = ["secrets", "serviceaccounts", "roles.rbac.authorization.k8s.io",
            "rolebindings.rbac.authorization.k8s.io", "events", "events.events.k8s.io"]


def _map(value: object) -> Object:
    return value if isinstance(value, dict) else {}


def _uid(record: Object) -> object:
    return _map(record.get("metadata")).get("uid")


def _count(value: object, expected: int) -> bool:
    return type(value) is int and value == expected


def _matching_scope(spec: Object, plan: BackupPlan | RestorePlan) -> bool:
    namespaces = spec.get("includedNamespaces")
    excluded = spec.get("excludedResources")
    filters = ("labelSelector", "orLabelSelectors", "excludedNamespaces", "includedResources",
               "includedNamespaceScopedResources", "excludedNamespaceScopedResources",
               "includedClusterScopedResources", "excludedClusterScopedResources")
    return (
        isinstance(namespaces, list) and all(isinstance(n, str) for n in namespaces)
        and sorted(namespaces) == sorted(entry.source for entry in plan.entries)
        and spec.get("includeClusterResources") is (None if plan.expected_volumes else False)
        and isinstance(excluded, list) and all(k in excluded for k in EXCLUDED)
        and not any(spec.get(k) for k in filters)
    )


def _volumes(client: Client, namespace: str, expected: int, labels: dict[str, str] | None = None) -> bool:
    pvcs = client.get(f"/api/v1/namespaces/{namespace}/persistentvolumeclaims?limit=257") or {}
    items = pvcs.get("items")
    metadata = _map(pvcs.get("metadata"))
    if (not isinstance(items, list) or len(items) != expected or metadata.get("continue")
            or not _count(metadata.get("remainingItemCount", 0), 0)):
        return False
    names: set[str] = set()
    for item in items:
        meta = _map(_map(item).get("metadata"))
        name = meta.get("name")
        tags = _map(meta.get("labels"))
        if (not isinstance(name, str) or not name or name in names or meta.get("deletionTimestamp")
                or _map(_map(item).get("status")).get("phase") != "Bound"
                or any(tags.get(k) != v for k, v in (labels or {}).items())):
            return False
        names.add(name)
    return True


def _good_backup(record: Object, plan: BackupPlan | RestorePlan) -> bool:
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
        and _matching_scope(spec, plan) and spec.get("storageLocation") == plan.storage
        and spec.get("snapshotVolumes") is (plan.expected_volumes > 0)
        and not spec.get("defaultVolumesToFsBackup")
        and status.get("phase") == "Completed" and bool(status.get("completionTimestamp"))
        and not status.get("warnings") and not status.get("errors")
        and type(count) is int and count > 0 and _count(progress.get("totalItems"), count)
        and _count(status.get("volumeSnapshotsAttempted", 0), plan.expected_volumes)
        and _count(status.get("volumeSnapshotsCompleted", 0), plan.expected_volumes)
        and _count(status.get("csiVolumeSnapshotsAttempted", 0), 0)
        and _count(status.get("csiVolumeSnapshotsCompleted", 0), 0)
    )


def _storage_matches(plan: BackupPlan | RestorePlan, client: Client, root: str) -> bool:
    location = client.get(f"{root}/backupstoragelocations/{plan.storage}") or {}
    return (_uid(location) == plan.storage_uid and _map(location.get("status")).get("phase") == "Available"
            and not _map(location.get("metadata")).get("deletionTimestamp"))


def _sources_match(plan: BackupPlan, client: Client) -> bool:
    for entry in plan.entries:
        namespace = client.get("/api/v1/namespaces/" + entry.source) or {}
        if (_uid(namespace) != entry.source_uid or _map(namespace.get("metadata")).get("deletionTimestamp")
                or _map(namespace.get("status")).get("phase") != "Active"
                or not _volumes(client, entry.source, entry.volumes)):
            return False
    return True


def _spec(plan: BackupPlan | RestorePlan, client: Client, root: str) -> Object:
    if not _storage_matches(plan, client, root):
        raise Blocked("备份存储不可用或已替换")
    base: Object = {"includedNamespaces": [entry.source for entry in plan.entries],
                    "excludedResources": list(EXCLUDED)}
    # With explicit namespaces Velero's automatic mode lets PVCs bring in related PVs.
    if not plan.expected_volumes:
        base["includeClusterResources"] = False
    if isinstance(plan, BackupPlan):
        if not _sources_match(plan, client):
            raise Blocked("来源命名空间或卷清单不可用，请核对身份、卷数及绑定状态")
        return {**base, "storageLocation": plan.storage, "ttl": f"{plan.ttl_hours}h0m0s",
                "snapshotVolumes": plan.expected_volumes > 0, "defaultVolumesToFsBackup": False}
    backup = client.get(f"{root}/backups/{plan.backup}") or {}
    if _uid(backup) != plan.backup_uid or not _good_backup(backup, plan):
        raise Blocked("备份未完成、已过期、已更换或卷覆盖与方案不符")
    for target in plan.mapping.values():
        if client.get("/api/v1/namespaces/" + target) is not None:
            raise Blocked("恢复目标已存在，禁止覆盖")
    return {**base, "backupName": plan.backup, "namespaceMapping": plan.mapping,
            "restorePVs": plan.expected_volumes > 0, "existingResourcePolicy": "none"}


def _restored(plan: RestorePlan, client: Client, row: Object) -> Outcome:
    spec, state = _map(row.get("spec")), _map(row.get("status"))
    progress = _map(state.get("progress"))
    count = progress.get("itemsRestored")
    root = f"/apis/velero.io/v1/namespaces/{plan.namespace}"
    backup = client.get(f"{root}/backups/{plan.backup}") or {}
    if (_uid(backup) != plan.backup_uid or not _storage_matches(plan, client, root)
            or not _good_backup(backup, plan)):
        return Outcome("unknown", "恢复来源或备份存储与工单不匹配")
    if (spec.get("backupName") != plan.backup or spec.get("namespaceMapping") != plan.mapping
            or not _matching_scope(spec, plan) or spec.get("restorePVs") is not (plan.expected_volumes > 0)
            or spec.get("existingResourcePolicy") != "none"
            or not state.get("completionTimestamp") or state.get("warnings") or state.get("errors")
            or type(count) is not int or count <= 0 or not _count(progress.get("totalItems"), count)):
        return Outcome("unknown", "恢复条数、来源、警告或错误需要核实")
    labels = {"velero.io/backup-name": plan.backup, "velero.io/restore-name": str(_map(row["metadata"])["name"])}
    for entry in plan.entries:
        target = client.get("/api/v1/namespaces/" + entry.target) or {}
        if (_map(target.get("status")).get("phase") != "Active"
                or _map(target.get("metadata")).get("deletionTimestamp")):
            return Outcome("unknown", "尚未确认全部恢复命名空间可用")
        if not _volumes(client, entry.target, entry.volumes, labels):
            return Outcome("unknown", "恢复卷归属、数量或绑定状态尚未核实")
    return Outcome("succeeded", f"已恢复 {count} 项至 {len(plan.entries)} 个命名空间，确认绑定卷 {plan.expected_volumes} 个")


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
    if not _storage_matches(plan, client, root) or not _sources_match(plan, client):
        return Outcome("unknown", "备份存储、来源或卷清单已变化，请核实原工单")
    if not _good_backup(row, plan):
        return Outcome("unknown", "备份完成标志与备份范围、卷快照或有效期不一致")
    return Outcome("succeeded", f"备份 {name}，UID {_uid(row)}，已确认 {plan.expected_volumes} 个卷快照")
