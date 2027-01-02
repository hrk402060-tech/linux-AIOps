"""Create-only Kubernetes operations for a new platform infrastructure plan."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any, BinaryIO
from uuid import UUID

from platform_layout import Data, require, unique

KINDS = {"PersistentVolumeClaim": "persistentvolumeclaims", "Cluster": "clusters.postgresql.cnpg.io",
         "ImageCatalog": "imagecatalogs.postgresql.cnpg.io"}


def contains(observed: Any, expected: Any) -> bool:
    """Allow API defaults without accepting changes to configured fields."""
    if isinstance(expected, dict):
        return isinstance(observed, dict) and all(
            key in observed and contains(observed[key], val) for key, val in expected.items())
    return type(expected) is type(observed) and observed == expected


def verify(obj: Data, expected: Data) -> str:
    meta = obj["metadata"]
    require(not meta.get("deletionTimestamp") and contains(obj, expected), "resource changed")
    if obj["kind"] == "Cluster":
        require(not (set(obj["spec"]["bootstrap"]) & {"recovery", "pg_basebackup"})
                and not obj["spec"]["bootstrap"]["initdb"].get("secret"), "unexpected database bootstrap")
    if obj["kind"] == "PersistentVolumeClaim":
        require(not obj["spec"].get("dataSource") and not obj["spec"].get("dataSourceRef"),
                "existing storage source")
    return meta.get("uid", "")


def ready(cluster: Data, claim: Data) -> Data:
    status = cluster.get("status", {})
    primary = status.get("currentPrimary", "")
    conditions = [c for c in status.get("conditions", []) if c.get("type") == "Ready"]
    healthy = (len(conditions) == 1 and conditions[0].get("status") == "True"
               and ("observedGeneration" not in conditions[0] or
                    conditions[0]["observedGeneration"] == cluster["metadata"].get("generation")))
    database = bool(status.get("instances") == status.get("readyInstances") == 3 and healthy
                    and re.fullmatch(r"platform-db-[1-9][0-9]*", primary)
                    and status.get("targetPrimary") == primary and status.get("writeService") == "platform-db-rw")
    volume = claim.get("status", {})
    storage = bool(volume.get("phase") == "Bound" and volume.get("accessModes") == ["ReadWriteMany"]
                   and claim["spec"].get("volumeName"))
    return {"phase": "provisioned" if database and storage else "provisioning",
            "database_ready": database, "storage_bound": storage,
            "ready_instances": status.get("readyInstances", 0), "application_enabled": False}


def append(file: BinaryIO, record: Data) -> None:
    file.write((json.dumps(record, sort_keys=True) + "\n").encode())
    file.flush()
    os.fsync(file.fileno())


@dataclass(frozen=True)
class Target:
    config: Data
    kubeconfig: Path
    objects: list[Data]
    pin: str

    def call(self, *args: str, data: Data | None = None, names: bool = False) -> Any:
        flags = ["kubectl", "--kubeconfig", str(self.kubeconfig), "--context", self.config["context"],
                 "--namespace", self.config["namespace"], "--request-timeout=15s"]
        command = [*flags, *args, "-o", "name" if names else "json"]
        try:
            process = subprocess.run(command, input=json.dumps(data).encode() if data else b"",
                                     capture_output=True, timeout=25)
        except subprocess.TimeoutExpired:
            raise RuntimeError("请求超时，请先核对现场资源和回执，勿直接重试创建。") from None
        if process.returncode:
            # An authentication helper can echo sensitive input; do not forward raw output.
            label = args[1] if args[0] == "get" else (data or {})["kind"]
            raise RuntimeError(f"{label} 请求失败。请核对权限、资源和准入策略；创建结果不明时请勿重放。")
        return bool(process.stdout.strip()) if names else json.loads(process.stdout, object_pairs_hook=unique)

    def identity(self) -> None:
        ns = self.call("get", "namespace", self.config["namespace"])
        meta = ns["metadata"]
        require(ns["status"]["phase"] == "Active" and not meta.get("deletionTimestamp")
                and meta["uid"] == self.config["namespace_uid"] and meta["name"] == self.config["namespace"],
                "namespace identity mismatch")

    def preflight(self) -> None:
        self.identity()
        for field in ("storage_class", "database_storage_class"):
            sc = self.call("get", "storageclass", self.config[field])
            require(sc["metadata"]["name"] == self.config[field] and not sc["metadata"].get("deletionTimestamp")
                    and sc.get("provisioner") and sc["provisioner"] != "kubernetes.io/no-provisioner",
                    "dynamic provisioner required")
            if field == "storage_class" and sc.get("volumeBindingMode", "Immediate") != "Immediate":
                raise RuntimeError("共享存储类必须支持 Immediate，以便启动应用前核对绑定。")
        resources = ",".join(["pods", "services", "deployments", "statefulsets", "jobs", *KINDS.values()])
        if self.call("get", resources, names=True):
            raise RuntimeError("目标命名空间已有工作负载、服务、数据库或存储，请使用新的专属命名空间。")
        if self.call("get", "secret", "platform-db-ca", "platform-db-app", "platform-db-server",
                     "platform-db-replication", "platform-db-superuser", "--ignore-not-found", names=True):
            raise RuntimeError("发现同名数据库凭据，请勿接管已有站点。")
        for item in self.objects:
            preview = self.call("create", "--validate=strict", "--dry-run=server", "-f", "-", data=item)
            verify(preview, item)

    def create(self, receipt: Path) -> Data:
        require(not os.path.lexists(receipt), "existing receipt")
        self.preflight()
        with receipt.open("xb") as file:
            append(file, {"plan_sha256": self.pin})
            for item in self.objects:
                self.identity()
                response = self.call("create", "--validate=strict", "-f", "-", data=item)
                uid = response["metadata"]["uid"]
                require(str(UUID(uid)) == uid, "invalid resource UID")
                append(file, {"name": item["metadata"]["name"], "kind": item["kind"], "uid": uid})
                verify(response, item)
        return {"phase": "created", "created": True, "application_enabled": False}

    def status(self, receipt: Path) -> Data:
        require(not receipt.is_symlink() and receipt.is_file() and receipt.stat().st_size <= 4096,
                "invalid receipt")
        records = [json.loads(row, object_pairs_hook=unique) for row in receipt.read_bytes().splitlines()]
        require(len(records) == len(self.objects) + 1 and records[0] == {"plan_sha256": self.pin},
                "incomplete receipt or wrong plan")
        self.identity()
        found = {}
        for item, record in zip(self.objects, records[1:], strict=True):
            kind, name = item["kind"], item["metadata"]["name"]
            current = self.call("get", KINDS[kind], name)
            uid = verify(current, item)
            require(str(UUID(uid)) == uid and record == {"name": name, "kind": kind, "uid": uid},
                    "resource identity mismatch")
            found[kind] = current
        return ready(found["Cluster"], found["PersistentVolumeClaim"])
