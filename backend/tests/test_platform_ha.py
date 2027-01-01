"""Render tests for the full platform active / standby deployment."""
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import platform_ha as ha  # noqa: E402
import source_install  # noqa: E402


def config() -> dict:
    return {"namespace": "ops-ha", "origin": "https://ops.example.test", "storage_class": "rwx-locks",
            "storage_locking_confirmed": True,
            "images": {v: f"registry.example.test/app/{v}@sha256:" + str(i) * 64
                       for i, v in enumerate(("backend", "frontend"), 1)},
            "database": {"rw_host": "rw.pg.example.test", "port": 5432, "database": "site_ha",
                         "user": "site_owner", "database_oid": 17001, "failover_confirmed": True}}


def test_unified_launcher_does_not_overwrite_existing_ha_manifests(tmp_path: Path) -> None:
    source = tmp_path / "site.json"
    source.write_text(json.dumps(config()), encoding="utf8")
    target = tmp_path / "plan"
    args = ["--config", str(source), "--output", str(target)]
    assert source_install.main(["ha-render", *args]) == 0
    assert source_install.main(["ha-check", *args]) == 0
    assert source_install.main(["ha-render", *args]) == 1
    (target / "03-app.json").write_bytes(b"{}")
    assert source_install.main(["ha-check", *args]) == 1
    assert (target / "03-app.json").read_bytes() == b"{}"


def resources() -> dict:
    files = ha.generate(config())
    assert list(files) == ["01-storage.json", "02-init.json", "03-app.json"]
    return {(item["kind"], item["metadata"]["name"]): item
            for data in files.values() for item in json.loads(data)["items"]}


@pytest.mark.parametrize("prop,invalid", [
    ("origin", "http://ops.example.test"), ("namespace", "default"), ("storage_locking_confirmed", False),
    ("database.rw_host", "127.0.0.1"), ("database.database_oid", True), ("database.user", "postgres"),
    ("database.database", "sentinel"), ("database.failover_confirmed", False), ("database.password", "invalid"),
    ("images.backend", "app:latest"), ("database.port", 65536), ("database.mode", "cnpg"),
])
def test_reject_unsafe_ha_config(prop: str, invalid: object) -> None:
    cfg = config()
    parent, _, key = prop.rpartition(".")
    (cfg[parent] if parent else cfg)[key] = invalid
    with pytest.raises(ValueError):
        ha.generate(cfg)


def test_full_platform_only_leader_serves_and_workloads_spread() -> None:
    objs = resources()
    for kind, role in (("StatefulSet", "backend"), ("Deployment", "frontend")):
        spec = objs[kind, role]["spec"]
        pod = spec["template"]["spec"]
        assert pod["automountServiceAccountToken"] is False and spec["replicas"] == 2
        rule, = pod["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
        assert rule["topologyKey"] == "kubernetes.io/hostname"
        assert rule["labelSelector"] == spec["selector"] == objs["PodDisruptionBudget", role]["spec"]["selector"]
        assert objs["Service", role]["spec"]["selector"] == spec["selector"]["matchLabels"]
        assert not objs["Service", role]["spec"].get("publishNotReadyAddresses")
        container, = pod["containers"]
        assert container["securityContext"]["readOnlyRootFilesystem"]
        assert "AUTH_BOOTSTRAP_PASSWORD" not in json.dumps(container)
        if role == "backend":
            assert spec["podManagementPolicy"] == "Parallel" and spec["updateStrategy"]["type"] == "OnDelete"
            assert "platform_ha_runtime.py" in " ".join(container["command"])
            assert not container.get("livenessProbe", {}).get("httpGet")
            assert container["readinessProbe"]["exec"]["command"][-1] == "ready"
            env = {e["name"]: e for e in container["env"]}
            assert env["PGSSLMODE"]["value"] == "verify-full" and env["PGTARGETSESSIONATTRS"]["value"] == "read-write"
            assert env["PGHOST"]["value"] == "rw.pg.example.test"
            for key in ("API_ADMIN_TOKEN", "CREDENTIAL_MASTER_KEY", "PGPASSWORD"):
                assert "secretKeyRef" in env[key]["valueFrom"]
        else:
            assert "PGPASSWORD" not in json.dumps(pod)
    assert not any(key[0] == "Secret" for key in objs)
    pvc = objs["PersistentVolumeClaim", "platform-storage"]["spec"]
    assert pvc["accessModes"] == ["ReadWriteMany"]


def test_initialization_is_one_shot_and_configuration_is_immutable() -> None:
    objs = resources()
    job = objs["Job", "platform-init"]["spec"]
    assert job["backoffLimit"] == 0 and job["template"]["spec"]["restartPolicy"] == "Never"
    assert "AUTH_BOOTSTRAP_PASSWORD" in json.dumps(job)
    data = {}
    for (kind, name), obj in objs.items():
        if kind == "ConfigMap":
            assert obj["immutable"] is True and len(name) <= 63
            data.update(obj["data"])
    assert "src.main:app" in data["platform_ha_runtime.py"]
    assert "management_app" not in json.dumps(data)
    assert "platform_preflight" in data["platform_ha_bootstrap.py"]
    assert "http://backend:8000" in data["nginx.conf"] and "listen 8080;" in data["nginx.conf"]
    assert "proxy_set_header Upgrade" in data["nginx.conf"]


def test_offline_check_refuses_changed_or_extra_files(tmp_path: Path) -> None:
    cfg = config()
    site = tmp_path / "site.json"
    site.write_text(json.dumps(cfg))
    out = tmp_path / "manifests"
    args = ["--config", str(site), "--output", str(out)]
    assert ha.main(["render", *args]) == 0 and ha.main(["check", *args]) == 0
    assert ha.main(["render", *args]) == 1
    other = deepcopy(cfg)
    other["namespace"] = "another"
    site.write_text(json.dumps(other))
    assert ha.main(["check", *args]) == 1
    site.write_text(json.dumps(cfg))
    (out / "extra").touch()
    assert ha.main(["check", *args]) == 1
