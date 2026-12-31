"""Render or check offline management HA manifests; never contact a cluster."""
import argparse
import hashlib
from ipaddress import ip_address
import json
from pathlib import Path
import re
import sys
from typing import Any
from urllib.parse import urlsplit

Data = dict[str, Any]
LABEL = "app.kubernetes.io/name"
DNS = r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?"
IMAGE = r"([a-z0-9.-]+)(?::([1-9][0-9]{0,4}))?/(?:[a-z0-9]+(?:[._-][a-z0-9]+)*/)*[a-z0-9]+(?:[._-][a-z0-9]+)*@sha256:[a-f0-9]{64}"
GROUP = "postgresql.cnpg.io"
SECURITY = {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}}
POD = {"automountServiceAccountToken": False, "enableServiceLinks": False,
       "securityContext": {"runAsNonRoot": True, "runAsUser": 10001, "runAsGroup": 10001,
                           "seccompProfile": {"type": "RuntimeDefault"}},
       "nodeSelector": {"kubernetes.io/os": "linux", "kubernetes.io/arch": "amd64"}}


def require(condition: object) -> None:
    if not condition:
        raise ValueError("invalid site configuration or manifest")


def unique(items: list[tuple[str, object]]) -> Data:
    require(len(items) == len(dict(items)))
    return dict(items)


def dns(name: str, *, host: bool = False) -> None:
    require(len(name) <= 253 and all(re.fullmatch(DNS, part) for part in name.split(".")))
    if host:
        require("." in name and not name.endswith(".localhost"))
        try:
            ip_address(name)
        except ValueError:
            return
        raise ValueError("expected a DNS host")


def validate(site: Data) -> None:
    require(set(site) == {"namespace", "origin", "images", "backup_storage_class", "database"})
    ns = site["namespace"]
    require(re.fullmatch(DNS, ns) and not ns.startswith("kube-") and ns != "default")
    dns(site["backup_storage_class"])
    url = urlsplit(site["origin"])
    dns(url.hostname or "", host=True)
    require(url.scheme == "https" and (url.port is None or 0 < url.port <= 65535))
    require(site["origin"] == f"https://{url.hostname}" + (f":{url.port}" if url.port else ""))
    db, images = site["database"], site["images"]
    require(set(images) == {"api", "web", "init"})
    refs = list(images.values())
    if db["mode"] == "cnpg":
        require(set(db) == {"mode", "storage_class", "image"})
        dns(db["storage_class"])
        refs.append(db["image"])
    else:
        require(set(db) == {"mode", "rw_host", "failover_confirmed"})
        require(db["mode"] == "external" and db["failover_confirmed"] is True)
        dns(db["rw_host"], host=True)
    for image in refs:
        match = re.fullmatch(IMAGE, image)
        if not match or (match[2] and int(match[2]) > 65535) or len(image) > 350:
            raise ValueError("invalid image reference")
        dns(match[1], host=True)
    require(len({item.split("@")[1] for item in refs}) == len(refs))


def resource(site: Data, kind: str, name: str, spec: Data, version: str = "v1") -> Data:
    return {"apiVersion": version, "kind": kind, "metadata": {"name": name, "namespace": site["namespace"]},
            "spec": spec}


def storage(site: Data) -> list[Data]:
    db = site["database"]
    pvc = resource(site, "PersistentVolumeClaim", "management-backups", {
        "storageClassName": site["backup_storage_class"], "accessModes": ["ReadWriteMany"],
        "resources": {"requests": {"storage": "20Gi"}},
    })
    if db["mode"] == "external":
        return [pvc]
    catalog = resource(site, "ImageCatalog", "management-pg16", {
        "images": [{"major": 16, "image": db["image"]}],
    }, GROUP + "/v1")
    cluster = resource(site, "Cluster", "management-db", {
        "instances": 3, "enableSuperuserAccess": False, "enablePDB": True,
        "imageCatalogRef": {"apiGroup": GROUP, "kind": "ImageCatalog", "name": "management-pg16", "major": 16},
        "storage": {"storageClass": db["storage_class"], "size": "20Gi"},
        "bootstrap": {"initdb": {"owner": "manager", "database": "management",
                                 "secret": {"name": "management-db-login"}}},
        "affinity": {"enablePodAntiAffinity": True, "podAntiAffinityType": "required",
                     "topologyKey": "kubernetes.io/hostname",
                     "nodeSelector": {"kubernetes.io/os": "linux", "kubernetes.io/arch": "amd64"}},
        "postgresql": {"synchronous": {"method": "any", "number": 1,
                                      "dataDurability": "required", "failoverQuorum": True}},
    }, GROUP + "/v1")
    return [pvc, catalog, cluster]


def secret(variable: str, name: str, key: str) -> Data:
    return {"name": variable, "valueFrom": {"secretKeyRef": {"name": name, "key": key}}}


def env(site: Data) -> list[Data]:
    values = {
        "PGHOST": site["database"].get("rw_host", "management-db-rw"), "PGPORT": "5432",
        "PGDATABASE": "management", "PGUSER": "manager", "PGCONNECT_TIMEOUT": "5",
        "PGTARGETSESSIONATTRS": "read-write", "PGSSLMODE": "verify-full",
        "PGSSLROOTCERT": "/etc/pg-ca/ca.crt", "DATABASE_URL": "postgresql+psycopg:///management",
    }
    return [{"name": key, "value": value} for key, value in values.items()] + [
        secret("PGPASSWORD", "management-db-login", "password"),
    ]


def volumes(site: Data, web: bool = False) -> list[Data]:
    result = [{"name": "tmp", "emptyDir": {"sizeLimit": "256Mi"}}]
    if not web:
        result += [
            {"name": "backups", "persistentVolumeClaim": {"claimName": "management-backups"}},
            {"name": "ca", "secret": {"secretName": "management-db-ca", "items": [
                {"key": "ca.crt", "path": "ca.crt"},
            ]}},
        ]
    return result


def container(site: Data, role: str) -> Data:
    item: Data = {"name": role, "image": site["images"][role], "imagePullPolicy": "IfNotPresent",
                  "securityContext": SECURITY, "volumeMounts": [{"name": "tmp", "mountPath": "/tmp"}],
                  "resources": {"requests": {"cpu": "100m", "memory": "128Mi"},
                                "limits": {"cpu": "2", "memory": "1Gi"}}}
    if role != "web":
        item["env"] = env(site)
        item["volumeMounts"].append({"name": "ca", "mountPath": "/etc/pg-ca", "readOnly": True})
    if role == "api":
        item["volumeMounts"].append({"name": "backups", "mountPath": "/var/lib/linux-ops"})
    return item


def job(site: Data) -> Data:
    setup = {"command": ["python", "-B", "/opt/management_ha_bootstrap.py"]}
    check = {**container(site, "api"), **setup, "name": "check-empty", "args": ["preflight"]}
    account = {**container(site, "api"), **setup, "name": "first-account", "args": ["bootstrap"]}
    account["env"] += [{"name": "AUTH_BOOTSTRAP_USERNAME", "value": "admin"},
                       secret("AUTH_BOOTSTRAP_PASSWORD", "management-bootstrap", "password")]
    pod = {**POD, "restartPolicy": "Never", "volumes": volumes(site),
           "initContainers": [check, container(site, "init")], "containers": [account]}
    return resource(site, "Job", "management-bootstrap", {
        "backoffLimit": 0, "activeDeadlineSeconds": 600, "template": {"spec": pod},
    }, "batch/v1")


def workload(site: Data, role: str) -> list[Data]:
    name = "management-" + role
    labels = {LABEL: name}
    selector = {"matchLabels": labels}
    web = role == "web"
    item = container(site, role)
    if not web:
        item["env"] += [
            secret("CREDENTIAL_MASTER_KEY", "management-vault", "master"),
            {"name": "AUTH_COOKIE_NAME", "value": "mgmt_" + site["namespace"].replace("-", "_")},
            {"name": "AUTH_COOKIE_SECURE", "value": "true"}, {"name": "ALLOWED_ORIGINS", "value": site["origin"]},
        ]
    port = 8080 if web else 8000
    item["ports"] = [{"containerPort": port, "name": "http"}]
    item["startupProbe"] = {"tcpSocket": {"port": "http"}, "periodSeconds": 2, "failureThreshold": 60}
    item["livenessProbe"] = {"tcpSocket": {"port": "http"}, "periodSeconds": 10, "failureThreshold": 6}
    item["readinessProbe"] = {"httpGet": {"path": "/api/health", "port": "http"},
                              "periodSeconds": 5, "failureThreshold": 2, "timeoutSeconds": 4}
    rule = {"labelSelector": selector, "topologyKey": "kubernetes.io/hostname"}
    pod = {**POD, "volumes": volumes(site, web), "containers": [item], "terminationGracePeriodSeconds": 90,
           "affinity": {"podAntiAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": [rule]}}}
    deploy = resource(site, "Deployment", name, {
        "replicas": 2, "selector": selector, "minReadySeconds": 5,
        "strategy": {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1}},
        "template": {"metadata": {"labels": labels}, "spec": pod},
    }, "apps/v1")
    pdb = resource(site, "PodDisruptionBudget", name, {"minAvailable": 1, "selector": selector}, "policy/v1")
    service = resource(site, "Service", name, {
        "selector": labels, "type": "ClusterIP", "ports": [{"name": "http", "port": port, "targetPort": "http"}],
    })
    return [service, pdb, deploy]


def generate(site: Data) -> dict[str, bytes]:
    validate(site)
    groups = {"01-storage.json": storage(site), "02-init.json": [job(site)],
              "03-app.json": workload(site, "api") + workload(site, "web")}
    return {name: (json.dumps({"apiVersion": "v1", "kind": "List", "items": items},
                              indent=2, sort_keys=True) + "\n").encode() for name, items in groups.items()}


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("action", choices=["render", "check"])
    cli.add_argument("--config", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    try:
        require(args.config.is_file() and args.config.stat().st_size < 16384)
        data = generate(json.loads(args.config.read_bytes(), object_pairs_hook=unique))
        root = args.output
        if args.action == "render":
            root.mkdir(mode=0o700)
            for name, content in data.items():
                with (root / name).open("xb") as f:
                    f.write(content)
        require(root.is_dir() and not root.is_symlink() and set(p.name for p in root.iterdir()) == set(data))
        for name, expected in data.items():
            path = root / name
            require(path.is_file() and not path.is_symlink() and path.stat().st_size == len(expected))
            require(path.read_bytes() == expected)
        print(json.dumps({name: hashlib.sha256(content).hexdigest() for name, content in data.items()}))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        print("Check the site configuration, approved digests and output directory.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
