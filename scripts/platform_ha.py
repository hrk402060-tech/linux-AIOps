"""Render or verify the full platform's active/standby Kubernetes resources offline."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from management_ha import DNS, IMAGE, LABEL, POD, SECURITY, dns, resource, secret
from platform_layout import IDENT, require, unique

SCRIPTS = Path(__file__).resolve().parent
RUNNER = "/opt/ops/platform_ha_runtime.py"
REVISION = "20261231_61"


def validate(site: dict) -> None:
    require(set(site) == {"namespace", "origin", "images", "storage_class", "storage_locking_confirmed", "database"}
            and site["storage_locking_confirmed"] is True, "verify shared locking first")
    ns = site["namespace"]
    require(re.fullmatch(DNS, ns) and not ns.startswith("kube-") and ns != "default", "invalid namespace")
    dns(site["storage_class"])
    url = urlsplit(site["origin"])
    dns(url.hostname or "", host=True)
    require(url.scheme == "https" and (url.port is None or 0 < url.port <= 65535)
            and site["origin"] == f"https://{url.hostname}" + (f":{url.port}" if url.port else ""), "invalid origin")
    images = site["images"]
    require(set(images) == {"frontend", "backend"}, "two application images required")
    for image in images.values():
        match = re.fullmatch(IMAGE, image)
        require(match and len(image) <= 350 and (not match[2] or int(match[2]) <= 65535), "invalid image")
        dns(match[1], host=True)
    require(len({v.split("@")[-1] for v in images.values()}) == 2, "duplicate image digest")
    db = site["database"]
    fields = {"rw_host", "port", "database", "user", "database_oid", "failover_confirmed"}
    if "provider" in db:
        fields.add("provider")
        require(db["provider"] == "cloudnative-pg" and db["rw_host"] == f"platform-db-rw.{ns}.svc"
                and db["database"] == db["user"] == "platform_site" and db["port"] == 5432,
                "managed database identity mismatch")
    require(set(db) == fields
            and db["failover_confirmed"] is True, "dedicated failover-capable database required")
    dns(db["rw_host"], host=True)
    require(not db["rw_host"].split(".")[-1].isdigit() and type(db["port"]) is int and 1 <= db["port"] <= 65535
            and type(db["database_oid"]) is int and 16384 <= db["database_oid"] < 2**32, "invalid database identity")
    for name in (db["database"], db["user"]):
        require(re.fullmatch(IDENT, name) and not name.startswith("pg_")
                and name not in {"postgres", "sentinel", "management", "manager", "template0", "template1"},
                "new database and role required")


def settings(site: dict) -> list[dict]:
    db = site["database"]
    env = {"PGHOST": db["rw_host"], "PGPORT": str(db["port"]), "PGDATABASE": db["database"],
           "PGUSER": db["user"], "PGSSLMODE": "verify-full", "PGSSLROOTCERT": "/etc/pg-ca/ca.crt",
           "PGTARGETSESSIONATTRS": "read-write", "PGCONNECT_TIMEOUT": "5", "DATABASE_URL": "postgresql+psycopg:///",
           "PYTHONPATH": "/app", "AUTH_COOKIE_SECURE": "true", "ALLOWED_ORIGINS": site["origin"],
           "AUTH_COOKIE_NAME": "ops_" + site["namespace"].replace("-", "_"), "AUTO_CREATE_SCHEMA": "false",
           "PLATFORM_DB_OID": str(db["database_oid"]), "PLATFORM_REVISION": REVISION}
    login = "platform-db-app" if db.get("provider") == "cloudnative-pg" else "platform-db-login"
    return [{"name": k, "value": v} for k, v in env.items()] + [
        secret("PGPASSWORD", login, "password"), secret("API_ADMIN_TOKEN", "platform-vault", "token"),
        secret("CREDENTIAL_MASTER_KEY", "platform-vault", "master")]


def nginx() -> str:
    config = (SCRIPTS.parent / "frontend/nginx.conf").read_text(encoding="utf-8")
    require(config.count("listen 80;") == 1 and "http://backend:8000" in config, "review frontend routing")
    config = config.replace("listen 80;", "listen 8080;").replace("X-Forwarded-Proto $scheme", "X-Forwarded-Proto https")
    return """worker_processes 1;
pid /tmp/nginx.pid;
error_log /dev/stderr warn;
events { worker_connections 1024; }
http {
    include /etc/nginx/mime.types;
    access_log off;
    proxy_next_upstream off;
    client_body_temp_path /tmp/client;
    proxy_temp_path /tmp/proxy;
    fastcgi_temp_path /tmp/fastcgi;
    uwsgi_temp_path /tmp/uwsgi;
    scgi_temp_path /tmp/scgi;
""" + config + "\n}\n"


def config_map(site: dict, role: str) -> dict:
    files = ("platform_ha_runtime.py", "platform_preflight.py", "platform_ha_bootstrap.py")
    data = ({"nginx.conf": nginx()} if role == "frontend"
            else {key: (SCRIPTS / key).read_text(encoding="utf-8") for key in files})
    sha = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return {"apiVersion": "v1", "kind": "ConfigMap", "immutable": True, "data": data,
            "metadata": {"namespace": site["namespace"], "name": role + "-config-" + sha[:16]}}


def pod(site: dict, role: str, config: dict) -> dict:
    mounts = [{"name": "tmp", "mountPath": "/tmp"}, {"name": "config", "mountPath": "/opt/ops", "readOnly": True}]
    vols = [{"name": "tmp", "emptyDir": {"sizeLimit": "256Mi"}},
            {"name": "config", "configMap": {"name": config["metadata"]["name"]}}]
    item = {"name": role, "image": site["images"][role], "imagePullPolicy": "IfNotPresent",
            "securityContext": SECURITY, "volumeMounts": mounts,
            "resources": {"requests": {"cpu": "100m", "memory": "128Mi"}, "limits": {"cpu": "2", "memory": "2Gi"}}}
    if role == "backend":
        mounts.extend([{"name": "storage", "mountPath": "/var/lib/linux-ops"},
                       {"name": "ca", "mountPath": "/etc/pg-ca", "readOnly": True}])
        vols.extend([{"name": "storage", "persistentVolumeClaim": {"claimName": "platform-storage"}},
                     {"name": "ca", "secret": {"secretName": "platform-db-ca",
                                               "items": [{"key": "ca.crt", "path": "ca.crt"}]}}])
        item.update(env=settings(site), workingDir="/app", command=["python", "-B", RUNNER])
    else:
        item.update(command=["nginx", "-c", "/opt/ops/nginx.conf", "-g", "daemon off;"])
    output = {**POD, "containers": [item], "volumes": vols, "terminationGracePeriodSeconds": 30}
    if role == "backend" and site["database"].get("provider") == "cloudnative-pg":
        output["securityContext"] = {**POD["securityContext"], "fsGroup": 10001,
                                     "fsGroupChangePolicy": "OnRootMismatch"}
    return output


def init(site: dict, config: dict) -> dict:
    template = pod(site, "backend", config)
    item = template["containers"][0]
    item["command"] = ["python", "-B", "/opt/ops/platform_ha_bootstrap.py"]
    item["env"].extend([{"name": "AUTH_BOOTSTRAP_USERNAME", "value": "admin"},
                        secret("AUTH_BOOTSTRAP_PASSWORD", "platform-bootstrap", "password")])
    template["restartPolicy"] = "Never"
    return resource(site, "Job", "platform-init", {
        "backoffLimit": 0, "activeDeadlineSeconds": 900, "template": {"spec": template}}, "batch/v1")


def workload(site: dict, role: str, config: dict) -> list[dict]:
    web = role == "frontend"
    labels = {LABEL: role}
    selector = {"matchLabels": labels}
    rule = {"labelSelector": selector, "topologyKey": "kubernetes.io/hostname"}
    template = pod(site, role, config)
    template["affinity"] = {"podAntiAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": [rule]}}
    item = template["containers"][0]
    port = 8080 if web else 8000
    item["ports"] = [{"containerPort": port, "name": "http"}]
    if web:
        item["livenessProbe"] = {"tcpSocket": {"port": "http"}, "periodSeconds": 10}
        item["readinessProbe"] = {"httpGet": {"path": "/", "port": "http"}, "periodSeconds": 5}
    else:
        item["readinessProbe"] = {"exec": {"command": ["python", "-B", RUNNER, "ready"]},
                                  "periodSeconds": 3, "timeoutSeconds": 2, "failureThreshold": 1}
    strategy = {"strategy": {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1}}} \
        if web else {"serviceName": "backend-pods", "podManagementPolicy": "Parallel",
                     "updateStrategy": {"type": "OnDelete"}}
    app = resource(site, "Deployment" if web else "StatefulSet", role, {
        "replicas": 2, "selector": selector, **strategy,
        "template": {"metadata": {"labels": labels}, "spec": template}}, "apps/v1")
    service = {"selector": labels, "ports": [{"name": "http", "port": port, "targetPort": "http"}]}
    items = [resource(site, "Service", role, service),
             resource(site, "PodDisruptionBudget", role, {"minAvailable": 1, "selector": selector}, "policy/v1")]
    if not web:
        items.append(resource(site, "Service", "backend-pods", {**service, "clusterIP": "None"}))
    return [*items, app]


def generate(site: dict) -> dict[str, bytes]:
    validate(site)
    api, web = config_map(site, "backend"), config_map(site, "frontend")
    pvc = resource(site, "PersistentVolumeClaim", "platform-storage", {
        "storageClassName": site["storage_class"], "accessModes": ["ReadWriteMany"],
        "resources": {"requests": {"storage": "20Gi"}}})
    groups = {"01-storage.json": [pvc], "02-init.json": [api, init(site, api)],
              "03-app.json": [api, web, *workload(site, "backend", api), *workload(site, "frontend", web)]}
    if site["database"].get("provider") == "cloudnative-pg":
        del groups["01-storage.json"]
    return {name: (json.dumps({"apiVersion": "v1", "kind": "List", "items": entries},
                              sort_keys=True, indent=2) + "\n").encode() for name, entries in groups.items()}


def main(argv: list[str]) -> int:
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("action", choices=("render", "check"))
    cli.add_argument("--config", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        cfg, out = args.config, args.output
        require(not cfg.is_symlink() and cfg.is_file() and cfg.stat().st_size <= 16384, "invalid config file")
        data = generate(json.loads(cfg.read_bytes(), object_pairs_hook=unique))
        if args.action == "render":
            out.mkdir(mode=0o700)
            for name, raw in data.items():
                with (out / name).open("xb") as dest:
                    dest.write(raw)
        require(out.is_dir() and not out.is_symlink() and {p.name for p in out.iterdir()} == set(data),
                "unexpected output inventory")
        for name, raw in data.items():
            path = out / name
            require(path.is_file() and not path.is_symlink() and path.stat().st_size == len(raw)
                    and path.read_bytes() == raw, "changed manifest")
        print(json.dumps({name: hashlib.sha256(raw).hexdigest() for name, raw in data.items()}, sort_keys=True))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError) as exc:
        print("Check platform HA configuration and manifests:", type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
