"""Prepare a new full-platform site's Kubernetes storage and three-instance PG16."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from uuid import UUID

from management_ha import Data, GROUP, IMAGE, dns, resource
from platform_layout import require, unique
import platform_ha as ha

FIELDS = {"namespace", "namespace_uid", "context", "origin", "storage_class", "database_storage_class", "images"}


def handoff(cfg: Data, oid: int) -> Data:
    ns = cfg["namespace"]
    db = {"provider": "cloudnative-pg", "rw_host": f"platform-db-rw.{ns}.svc", "port": 5432,
          "user": "platform_site", "database": "platform_site", "database_oid": oid, "failover_confirmed": True}
    site = {"namespace": ns, "origin": cfg["origin"], "storage_class": cfg["storage_class"],
            "images": {name: cfg["images"][name] for name in ("backend", "frontend")},
            "storage_locking_confirmed": True, "database": db}
    ha.validate(site)
    return site


def validate(cfg: Data) -> None:
    require(set(cfg) == FIELDS, "unexpected infrastructure settings")
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:@-]{0,252}", cfg["context"]), "invalid context")
    uid = UUID(cfg["namespace_uid"])
    require(str(uid) == cfg["namespace_uid"] and uid.int != 0, "invalid namespace UID")
    images = cfg["images"]
    require(set(images) == {"backend", "frontend", "postgres"}, "expected exactly three images")
    require(len({ref.split("@")[-1] for ref in images.values()}) == 3, "duplicate digest")
    # Reuse the application contract for namespace, origin, images and RWX storage.
    handoff(cfg, 16384)
    dns(cfg["database_storage_class"])
    image = images["postgres"]
    match = re.fullmatch(IMAGE, image)
    require(match and len(image) <= 350 and (not match[2] or int(match[2]) <= 65535), "invalid PG image")
    dns(match[1], host=True)


def resources(cfg: Data) -> list[Data]:
    validate(cfg)
    catalog = resource(cfg, "ImageCatalog", "platform-pg16", {
        "images": [{"major": 16, "image": cfg["images"]["postgres"]}]}, GROUP + "/v1")
    cluster = resource(cfg, "Cluster", "platform-db", {
        "instances": 3, "enableSuperuserAccess": False, "enablePDB": True,
        "imageCatalogRef": {"apiGroup": GROUP, "kind": "ImageCatalog", "name": "platform-pg16", "major": 16},
        "bootstrap": {"initdb": {"database": "platform_site", "owner": "platform_site"}},
        "storage": {"storageClass": cfg["database_storage_class"], "size": "20Gi"},
        "affinity": {"enablePodAntiAffinity": True, "podAntiAffinityType": "required",
                     "topologyKey": "kubernetes.io/hostname",
                     "nodeSelector": {"kubernetes.io/os": "linux", "kubernetes.io/arch": "amd64"}},
        "postgresql": {"synchronous": {"method": "any", "number": 1, "dataDurability": "required",
                                      "failoverQuorum": True}},
    }, GROUP + "/v1")
    claim = resource(cfg, "PersistentVolumeClaim", "platform-storage", {
        "storageClassName": cfg["storage_class"], "accessModes": ["ReadWriteMany"], "volumeMode": "Filesystem",
        "resources": {"requests": {"storage": "20Gi"}}})
    for obj in (catalog, claim, cluster):
        obj["metadata"]["annotations"] = {"ops.workposition.io/site-uid": cfg["namespace_uid"]}
    return [catalog, claim, cluster]


def encode(data: Data) -> bytes:
    return (json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def plan(cfg: Data, out: Path, render: bool) -> str:
    raw = encode({"apiVersion": "v1", "kind": "List", "items": resources(cfg)})
    pin = hashlib.sha256(encode(cfg) + raw).hexdigest()
    path = out / "infra.json"
    if render:
        out.mkdir(mode=0o700)
        with path.open("xb") as stream:
            stream.write(raw)
    require(out.is_dir() and not out.is_symlink() and {p.name for p in out.iterdir()} == {path.name},
            "unexpected plan inventory")
    require(path.is_file() and not path.is_symlink() and path.stat().st_size == len(raw)
            and path.read_bytes() == raw, "changed plan")
    return pin


def cli(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="新建综合站的高可用 PostgreSQL 16 和共享存储。", allow_abbrev=False)
    modes = parser.add_subparsers(dest="action", required=True)
    for action, desc in (("render", "离线生成"), ("check", "离线核对"), ("preflight", "服务端预演"),
                         ("create", "仅新建资源"), ("status", "只读核对"), ("handoff", "交接给应用部署")):
        cmd = modes.add_parser(action, help=desc, allow_abbrev=False)
        cmd.add_argument("--config", type=Path, required=True)
        cmd.add_argument("--output", type=Path, required=True, help="基础设施清单目录")
        if action in ("render", "check"):
            continue
        cmd.add_argument("--kubeconfig", type=Path, required=True)
        if action in ("create", "status", "handoff"):
            cmd.add_argument("--receipt", type=Path, required=True, help="站外资源 UID 回执")
        if action == "create":
            cmd.add_argument("--confirm", required=True, help="已审核的 plan_sha256")
        if action == "handoff":
            cmd.add_argument("--database-oid", type=int, required=True)
            cmd.add_argument("--verified-failover", action="store_true", required=True)
            cmd.add_argument("--verified-locking", action="store_true", required=True)
            cmd.add_argument("--destination", type=Path, required=True, help="新的应用配置文件，必须在清单目录外")
    return parser.parse_args(argv)


def online(args: argparse.Namespace, cfg: Data, pin: str) -> Data:
    from platform_ha_cluster import Target

    require(not args.kubeconfig.is_symlink() and args.kubeconfig.is_file(), "explicit kubeconfig required")
    target = Target(cfg, args.kubeconfig.resolve(), resources(cfg), pin)
    if args.action == "preflight":
        target.preflight()
        return {"phase": "preflight", "created": False}
    require(not args.receipt.resolve().is_relative_to(args.output.resolve()), "receipt inside plan")
    if args.action == "create":
        require(args.confirm == pin, "confirmation mismatch")
        return target.create(args.receipt)
    status = target.status(args.receipt)
    if args.action == "handoff":
        require(status["phase"] == "provisioned", "infrastructure not ready")
        require(not args.destination.resolve().is_relative_to(args.output.resolve()), "destination inside plan")
        raw = encode(handoff(cfg, args.database_oid))
        with args.destination.open("xb") as file:
            file.write(raw)
        status.update(phase="handoff", config_sha256=hashlib.sha256(raw).hexdigest())
    return status


def main(argv: list[str]) -> int:
    args = cli(argv)
    try:
        path = args.config
        require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 16384, "invalid config file")
        cfg = json.loads(path.read_bytes(), object_pairs_hook=unique)
        pin = plan(cfg, args.output, args.action == "render")
        info = {"phase": args.action, "created": False}
        if args.action not in ("render", "check"):
            info = online(args, cfg, pin)
        print(json.dumps({"plan_sha256": pin, **info}, sort_keys=True))
        return 0
    except RuntimeError as exc:
        print(f"主备基础设施检查失败：{exc}", file=sys.stderr)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError, OverflowError) as exc:
        print(f"请核对配置、清单、目标身份及回执：{type(exc).__name__}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main(sys.argv[1:]))
