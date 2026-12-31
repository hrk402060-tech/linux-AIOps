"""Closed offline contract for approved cluster topology and namespace transfers."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from typing import Any
from uuid import UUID

Object = dict[str, Any]
LIMIT = 256 * 1024
STEPS = [
    ("target", "目标集群", "目标身份、隔离、控制面、etcd 和工作节点符合清册"),
    ("backup", "备份与存储", "备份来源、只读存储、归档摘要和一致性已核对"),
    ("restore", "隔离恢复", "恢复范围和结果已核对，未覆盖现有资源"),
    ("volumes", "持久卷", "卷清单、绑定和内容摘要符合清册"),
    ("workloads", "工作负载", "工作负载和就绪副本数符合清册"),
    ("read_write", "业务读写", "逐空间读取、写入、回读和清理已核对"),
    ("handover", "切换交接", "单写、切换、对账、保留源和回退准备已核对"),
]


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def encode(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def unique(pairs: list[tuple[str, object]]) -> Object:
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate JSON field")
    return result


def load(path: Path, pin: str) -> Object:
    require(stat.S_ISREG(path.lstat().st_mode), "regular files required")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), "invalid file type")
        data = stream.read(LIMIT + 1)
    require(len(data) <= LIMIT and digest(data) == pin, "file size or independent digest mismatch")
    result = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    require(isinstance(result, dict), "expected an object")
    return result


def fields(value: Object, names: str) -> None:
    require(isinstance(value, dict) and set(value) == set(names.split()), "missing or unapproved fields")


def pattern(value: object, rule: str) -> None:
    require(isinstance(value, str) and bool(re.fullmatch(rule, value)), "invalid identifier or digest")


def identifier(value: str) -> str:
    require(isinstance(value, str) and str(UUID(value)) == value and UUID(value).int > 0, "invalid UID")
    return value


def timestamp(value: str) -> datetime:
    pattern(value, r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")
    return datetime.fromisoformat(value)


def count(value: int, limit: int) -> None:
    require(type(value) is int and 1 <= value <= limit, "invalid count")


def name(value: str) -> None:
    pattern(value, r"[a-z][a-z0-9-]{0,61}[a-z0-9]|[a-z]")


def namespace(value: str) -> None:
    name(value)
    require(value not in {"default", "velero", "kubernetes", "kube-system", "cert-manager"}
            and not value.startswith(("kube-", "openshift-", "capi-", "cattle-", "flux-", "istio-")),
            "reserved namespace")


def validate_namespaces(plan: Object, ids: set[str]) -> None:
    spaces = plan["namespaces"]
    require(isinstance(spaces, list) and 1 <= len(spaces) <= 8, "invalid namespace count")
    names = {plan["velero_namespace"]}
    for row in spaces:
        fields(row, "source source_uid target volumes workloads read_sha256")
        for key in ("source", "target"):
            namespace(row[key])
            require(row[key] not in names, "namespace overlap")
            names.add(row[key])
        require(identifier(row["source_uid"]) not in ids, "namespace UID reused")
        ids.add(row["source_uid"])
        require(isinstance(row["volumes"], dict) and isinstance(row["workloads"], dict)
                and 1 <= len(row["workloads"]) <= 256, "invalid volume or workload list")
        for pvc, sha in row["volumes"].items():
            name(pvc)
            pattern(sha, "[a-f0-9]{64}")
        for workload, replicas in row["workloads"].items():
            kind, _, value = workload.partition("/")
            require(kind in {"deployment", "statefulset"}, "unsupported workload")
            name(value)
            count(replicas, 10000)
        pattern(row["read_sha256"], "[a-f0-9]{64}")
    require(volume_count(plan) <= 256, "too many volumes")


def volume_count(plan: Object) -> int:
    return sum(len(row["volumes"]) for row in plan["namespaces"])


def validate(plan: Object) -> None:
    fields(plan, "mode cluster_id cluster_revision batch_id approved_at expires_at source_uid target_uid "
           "version control_plane workers velero_namespace topology backup namespaces")
    count(plan["cluster_revision"], 2**31 - 1)
    count(plan["control_plane"], 9)
    require(plan["control_plane"] % 2 == 1, "odd control plane required")
    count(plan["workers"], 1000)
    pattern(plan["version"], r"v1\.[1-9][0-9]?\.(?:0|[1-9][0-9]{0,2})")
    name(plan["velero_namespace"])
    backup = plan["backup"]
    fields(backup, "name uid storage storage_uid archive_sha256 completed_at expires_at items restore_items")
    name(backup["name"])
    name(backup["storage"])
    pattern(backup["archive_sha256"], "[a-f0-9]{64}")
    count(backup["items"], 10**7)
    count(backup["restore_items"], backup["items"])
    require(timestamp(backup["completed_at"]) <= timestamp(plan["approved_at"]) <= datetime.now(timezone.utc)
            < timestamp(plan["expires_at"]) <= timestamp(backup["expires_at"]), "approval or backup expired")
    topology = plan["topology"]
    if plan["mode"] == "rebuild":
        fields(topology, "name namespace class_name class_uid worker_class")
        require(plan["target_uid"] is None, "new cluster must not have a preassigned UID")
        namespace(topology["namespace"])
        for key in ("name", "class_name", "worker_class"):
            name(topology[key])
        extra = topology["class_uid"]
    else:
        require(plan["mode"] == "migration" and topology is None, "invalid transfer mode")
        extra = plan["target_uid"]
    ids = {identifier(v) for v in (plan["cluster_id"], plan["source_uid"], plan["batch_id"],
                                   backup["uid"], backup["storage_uid"], extra)}
    require(len(ids) == 6, "identities overlap")
    validate_namespaces(plan, ids)
