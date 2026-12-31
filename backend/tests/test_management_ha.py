"""Verify the archive-root interface, without contacting any Kubernetes endpoint."""
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/management_ha.py"
Config = dict[str, Any]


def image(name: str, digit: int) -> str:
    return f"registry.example.test:5000/station/{name}@sha256:" + str(digit) * 64


def settings() -> Config:
    return {"namespace": "station", "origin": "https://station.example.test",
            "backup_storage_class": "shared-data",
            "images": {"api": image("api", 1), "web": image("web", 2), "init": image("init", 3)},
            "database": {"mode": "cnpg", "storage_class": "fast-block", "image": image("postgresql", 4)}}


def run(path: Path, config: Config, action: str = "render", success: bool = True) -> dict[str, Config]:
    spec, output = path / "site.json", path / "rendered"
    spec.write_text(json.dumps(config), encoding="utf8")
    process = subprocess.run([sys.executable, "-B", str(SCRIPT), action, "--config", str(spec),
                              "--output", str(output)], cwd=ROOT, capture_output=True, timeout=10)
    assert (process.returncode == 0) == success, process.stderr.decode(errors="replace")
    if not success:
        assert b"private-test" not in process.stdout + process.stderr
        return {}
    files = sorted(output.glob("*.json"))
    assert [p.name for p in files] == ["01-storage.json", "02-init.json", "03-app.json"]
    resources = [item for p in files for item in json.loads(p.read_bytes())["items"]]
    assert all(obj["metadata"]["namespace"] == "station" for obj in resources)
    assert not any(obj["kind"] in {"Secret", "Role", "RoleBinding", "ClusterRole"} for obj in resources)
    return {obj["kind"] + "/" + obj["metadata"]["name"]: obj["spec"] for obj in resources}


def env(container: Config) -> Config:
    return {item["name"]: item.get("value", item.get("valueFrom")) for item in container["env"]}


def test_three_database_instances_and_independent_bootstrap(tmp_path: Path) -> None:
    config = settings()
    data = run(tmp_path, config)
    db = data["Cluster/management-db"]
    assert db["instances"] == 3 and db["affinity"]["podAntiAffinityType"] == "required"
    assert db["postgresql"]["synchronous"] == {"method": "any", "number": 1,
                                                "dataDurability": "required", "failoverQuorum": True}
    catalog = data["ImageCatalog/" + db["imageCatalogRef"]["name"]]
    assert catalog["images"] == [{"major": 16, "image": config["database"]["image"]}]
    assert db["bootstrap"]["initdb"]["secret"]["name"] == "management-db-login"
    assert db["bootstrap"]["initdb"]["owner"] == "manager" and not db["enableSuperuserAccess"]
    job = data["Job/management-bootstrap"]
    pod = job["template"]["spec"]
    assert job["backoffLimit"] == 0 and pod["restartPolicy"] == "Never"
    check, schema = pod["initContainers"]
    account, = pod["containers"]
    assert [check["args"], account["args"]] == [["preflight"], ["bootstrap"]]
    assert schema["image"] == config["images"]["init"] and "command" not in schema
    for container in [check, schema, account]:
        assert env(container)["PGHOST"] == "management-db-rw"
        assert env(container)["PGSSLMODE"] == "verify-full"
        assert "AUTH_BOOTSTRAP_PASSWORD" not in env(container) or container == account
    assert env(account)["AUTH_BOOTSTRAP_PASSWORD"]["secretKeyRef"]["name"] == "management-bootstrap"
    assert data["PersistentVolumeClaim/management-backups"]["accessModes"] == ["ReadWriteMany"]
    assert data == run(tmp_path, config, action="check")


def test_services_failover_and_secret_separation(tmp_path: Path) -> None:
    config = settings()
    config["database"] = {"mode": "external", "rw_host": "primary.database.example.test", "failover_confirmed": True}
    data = run(tmp_path, config)
    assert not any(key.startswith(("Cluster/", "ImageCatalog/")) for key in data)
    for role in ["api", "web"]:
        name = "management-" + role
        spec = data[f"Deployment/{name}"]
        labels = spec["template"]["metadata"]["labels"]
        pod = spec["template"]["spec"]
        container, = pod["containers"]
        assert spec["replicas"] == 2 and spec["selector"]["matchLabels"] == labels
        assert spec["strategy"]["rollingUpdate"] == {"maxSurge": 0, "maxUnavailable": 1}
        assert data[f"Service/{name}"]["selector"] == labels
        pdb = data[f"PodDisruptionBudget/{name}"]
        assert pdb["minAvailable"] == 1 and pdb["selector"]["matchLabels"] == labels
        rule, = pod["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
        assert rule["labelSelector"]["matchLabels"] == labels and rule["topologyKey"] == "kubernetes.io/hostname"
        assert not pod["automountServiceAccountToken"] and pod["securityContext"]["runAsNonRoot"]
        assert container["securityContext"]["readOnlyRootFilesystem"]
        assert container["securityContext"]["capabilities"]["drop"] == ["ALL"]
        assert container["image"] == config["images"][role]
        assert container["readinessProbe"]["httpGet"]["path"] == "/api/health"
        assert "startupProbe" in container and "livenessProbe" in container
        if role == "web":
            assert "secret" not in json.dumps(pod).lower()
        else:
            values = env(container)
            assert values["PGHOST"] == config["database"]["rw_host"]
            assert values["PGTARGETSESSIONATTRS"] == "read-write" and values["AUTH_COOKIE_SECURE"] == "true"
            assert "AUTH_BOOTSTRAP_PASSWORD" not in values and "API_ADMIN_TOKEN" not in values
            assert values["CREDENTIAL_MASTER_KEY"]["secretKeyRef"]["name"] == "management-vault"
            assert values["PGPASSWORD"]["secretKeyRef"]["name"] == "management-db-login"
            assert any(v.get("persistentVolumeClaim", {}).get("claimName") == "management-backups"
                       for v in pod["volumes"])


@pytest.mark.parametrize("bad", [
    {"origin": "http://station.example.test"}, {"origin": "https://private-test@example.test"},
    {"namespace": "kube-system"}, {"backup_storage_class": "../local"},
    {"images": {"api": "registry.example.test/api:latest"}},
    {"database": {"mode": "external", "rw_host": "replica", "failover_confirmed": False}},
    {"database": {"mode": "external", "rw_host": "postgres://private-test@host", "failover_confirmed": True}},
    {"database": {"mode": "external", "rw_host": "127.0.0.1", "failover_confirmed": True}},
    {"command": "private-test"}, {"secret": "private-test"},
])
def test_invalid_requests_leave_no_manifests(tmp_path: Path, bad: Config) -> None:
    run(tmp_path, {**settings(), **bad}, success=False)
    assert not (tmp_path / "rendered").exists()


def test_reject_drift_and_never_overwrite(tmp_path: Path) -> None:
    config = settings()
    run(tmp_path, config)
    app = tmp_path / "rendered/03-app.json"
    app.write_text("{}", encoding="utf8")
    run(tmp_path, config, "check", success=False)
    run(tmp_path, config, "render", success=False)
    assert app.read_text(encoding="utf8") == "{}"


def test_only_approved_runtime_inputs_in_offline_builds() -> None:
    root = ROOT / "deploy/management/ha"
    for role in ("api", "web", "init"):
        recipe = (root / f"Dockerfile.{role}").read_text(encoding="utf8")
        assert "USER 10001:10001" in recipe and "FROM ${BASE}" in recipe
        assert not any(token in recipe for token in ["RUN ", "ADD ", "COPY . ", "src.main", "SECRET", "PASSWORD"])
        if role == "api":
            assert "src.management_app:app" in recipe and "management_ha_bootstrap.py" in recipe
        elif role == "init":
            assert "pg_restore" in recipe and "--single-transaction" in recipe and "--clean" not in recipe
        else:
            assert "/srv/web" in recipe
    nginx = (root / "nginx.conf").read_text(encoding="utf8")
    assert "http://management-api:8000" in nginx and "proxy_next_upstream off;" in nginx
