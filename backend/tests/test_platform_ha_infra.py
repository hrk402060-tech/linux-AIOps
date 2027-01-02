"""New Kubernetes infrastructure must not take ownership of an existing site."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import platform_ha as ha  # noqa: E402
import source_install as source  # noqa: E402


def site() -> dict:
    return {
        "namespace": "operations-new", "namespace_uid": str(uuid4()), "context": "approved-lab",
        "origin": "https://platform.example.test", "storage_class": "rwx-shared",
        "database_storage_class": "pg-block",
        "images": {key: f"registry.example.test/{key}@sha256:{str(i) * 64}"
                   for i, key in enumerate(("backend", "frontend", "postgres"), 1)},
    }


def plan(tmp_path: Path, config: dict) -> list[str]:
    file = tmp_path / "new.json"
    file.write_text(json.dumps(config), encoding="utf8")
    return ["--config", str(file), "--output", str(tmp_path / "new")]


def test_offline_plan_and_tamper_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("offline stage contacted a cluster")

    monkeypatch.setattr(subprocess, "run", forbidden)
    config = site()
    args = plan(tmp_path, config)
    assert source.main(["ha-infra", "render", *args]) == 0
    assert source.main(["ha-infra", "check", *args]) == 0
    assert source.main(["ha-infra", "render", *args]) == 1
    manifest = tmp_path / "new" / "infra.json"
    raw = manifest.read_bytes()
    objects = {item["kind"]: item["spec"] for item in json.loads(raw)["items"]}
    assert set(objects) == {"PersistentVolumeClaim", "ImageCatalog", "Cluster"}
    cluster = objects["Cluster"]
    assert cluster["instances"] == 3 and cluster["enableSuperuserAccess"] is False
    assert cluster["affinity"]["podAntiAffinityType"] == "required"
    assert cluster["postgresql"]["synchronous"]["failoverQuorum"] is True
    assert "secret" not in cluster["bootstrap"]["initdb"]
    assert cluster["storage"]["storageClass"] == "pg-block"
    assert objects["ImageCatalog"]["images"] == [{"major": 16, "image": config["images"]["postgres"]}]
    assert objects["PersistentVolumeClaim"]["accessModes"] == ["ReadWriteMany"]
    assert objects["PersistentVolumeClaim"]["storageClassName"] == "rwx-shared"
    manifest.write_bytes(raw.replace(b'"instances": 3', b'"instances": 1'))
    assert source.main(["ha-infra", "check", *args]) == 1


@pytest.mark.parametrize("field,value", [
    ("namespace", "default"), ("namespace_uid", "none"), ("context", "--other"),
    ("database_storage_class", "invalid/name"), ("origin", "http://example.test"),
    ("password", "unexpected"), ("images.postgres", "postgres:16"),
    ("images.postgres", "example.test/db@sha256:" + "1" * 64),
])
def test_reject_invalid_config(tmp_path: Path, field: str, value: str) -> None:
    data = site()
    parent, _, key = field.rpartition(".")
    (data[parent] if parent else data)[key] = value
    assert source.main(["ha-infra", "render", *plan(tmp_path, data)]) == 1
    assert not (tmp_path / "new").exists()


def test_postgresql_identity_is_not_a_prechecked_placeholder() -> None:
    import platform_ha_infra as infra

    config = site()
    managed = infra.handoff(config, 18889)
    objects = [item for data in ha.generate(managed).values() for item in json.loads(data)["items"]]
    assert not any(item["kind"] == "PersistentVolumeClaim" for item in objects)
    app = next(item for item in objects if item["kind"] == "StatefulSet")
    pod = app["spec"]["template"]["spec"]
    env = {item["name"]: item for item in pod["containers"][0]["env"]}
    assert env["PGHOST"]["value"] == "platform-db-rw.operations-new.svc"
    assert env["PLATFORM_DB_OID"]["value"] == "18889"
    assert env["PGPASSWORD"]["valueFrom"]["secretKeyRef"]["name"] == "platform-db-app"
    assert env["PGSSLMODE"]["value"] == "verify-full"
    assert any(v.get("secret", {}).get("secretName") == "platform-db-ca" for v in pod["volumes"])
    assert pod["securityContext"]["fsGroup"] == 10001
    assert "fsGroup" not in ha.POD["securityContext"]
    for field, invalid in [("rw_host", "somewhere.example.test"), ("user", "other"), ("port", 2222),
                           ("database_oid", 1), ("database", "other"), ("failover_confirmed", False)]:
        other = deepcopy(managed)
        other["database"][field] = invalid
        with pytest.raises(ValueError):
            ha.generate(other)


class Lab:
    """kubectl double: claim storage through create only, with asynchronous provisioning."""

    def __init__(self, config: dict) -> None:
        self.cfg = config
        self.uid = config["namespace_uid"]
        self.live: dict[str, dict] = {}
        self.calls: list[list[str]] = []
        self.conflict = False
        self.delay_binding = False
        self.error = False
        self.fail_after = 99

    def run(self, args: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        assert args[0] == "kubectl" and kwargs["timeout"] and kwargs.get("shell") is not True
        assert self.cfg["context"] in args and "--kubeconfig" in args
        self.calls.append(args)
        if self.error:
            return subprocess.CompletedProcess(args, 1, b"sensitive_output", b"sensitive_details")
        if "create" in args:
            assert "--validate=strict" in args
            data = json.loads(kwargs["input"])
            name = data["metadata"]["name"]
            data["metadata"]["uid"] = str(uuid4())
            if "--dry-run=server" not in args:
                assert name not in self.live
                if len(self.live) == self.fail_after:
                    raise subprocess.TimeoutExpired(args, 20)
                self.live[name] = data
        else:
            assert "get" in args
            what = args[args.index("get") + 1]
            if what == "namespace":
                data = {"metadata": {"name": self.cfg["namespace"], "uid": self.uid},
                        "status": {"phase": "Active"}}
            elif what == "storageclass":
                data = {"metadata": {"name": args[args.index("get") + 2]},
                        "volumeBindingMode": "WaitForFirstConsumer" if self.delay_binding else "Immediate",
                        "provisioner": "csi.example.test"}
            elif "-o" in args and args[args.index("-o") + 1] == "name":
                return subprocess.CompletedProcess(args, 0, b"claim/site\n" if self.conflict else b"", b"")
            else:
                data = self.live[args[args.index("get") + 2]]
        return subprocess.CompletedProcess(args, 0, json.dumps(data).encode(), b"")

    def provision(self) -> None:
        self.live["platform-storage"]["status"] = {"phase": "Bound", "accessModes": ["ReadWriteMany"]}
        self.live["platform-storage"]["spec"]["volumeName"] = "shared-187"
        self.live["platform-db"]["status"] = {
            "instances": 3, "readyInstances": 3, "currentPrimary": "platform-db-1",
            "targetPrimary": "platform-db-1", "writeService": "platform-db-rw",
            "conditions": [{"type": "Ready", "status": "True"}],
        }


@pytest.fixture()
def command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> tuple:
    cfg = site()
    lab = Lab(cfg)
    args = plan(tmp_path, cfg)
    monkeypatch.setattr(subprocess, "run", lab.run)
    assert source.main(["ha-infra", "render", *args]) == 0
    pin = json.loads(capsys.readouterr().out)["plan_sha256"]
    kube = tmp_path / "trusted.config"
    kube.touch()
    args.extend(["--kubeconfig", str(kube)])
    receipt = ["--receipt", str(tmp_path / "receipt.jsonl")]
    return lab, args, receipt, pin


def test_create_only_then_handoff(command: tuple, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    lab, args, receipt, pin = command
    assert source.main(["ha-infra", "preflight", *args]) == 0
    assert not lab.live
    create = ["ha-infra", "create", *args, *receipt, "--confirm", pin]
    assert source.main(create) == 0
    assert len(lab.live) == 3
    assert source.main(create) == 1
    capsys.readouterr()
    assert source.main(["ha-infra", "status", *args, *receipt]) == 0
    assert json.loads(capsys.readouterr().out)["phase"] == "provisioning"
    dest = tmp_path / "site.json"
    complete = ["ha-infra", "handoff", *args, *receipt, "--database-oid", "22222", "--verified-failover",
                "--verified-locking", "--destination", str(dest)]
    assert source.main(complete) == 1 and not dest.exists()
    lab.provision()
    assert source.main(complete) == 0
    assert source.main(complete) == 1
    assert source.main(["ha-render", "--config", str(dest), "--output", str(tmp_path / "app")]) == 0
    assert not (tmp_path / "app" / "01-storage.json").exists()
    assert "password" not in dest.read_text()
    assert "password" not in Path(receipt[-1]).read_text()


def test_preflight_explains_storage_and_keeps_raw_credentials_private(command: tuple,
                                                                   capsys: pytest.CaptureFixture) -> None:
    lab, args, receipt, pin = command
    lab.delay_binding = True
    assert source.main(["ha-infra", "create", *args, *receipt, "--confirm", pin]) == 1
    assert "Immediate" in capsys.readouterr().err
    assert not lab.live and not Path(receipt[-1]).exists()
    lab.error = True
    assert source.main(["ha-infra", "preflight", *args]) == 1
    out = capsys.readouterr()
    assert "sensitive_" not in out.out + out.err


@pytest.mark.parametrize("failure", ["wrong_pin", "wrong_uid", "existing", "uncertain"])
def test_refuse_conflicts_or_replay(command: tuple, failure: str) -> None:
    lab, args, receipt, pin = command
    if failure == "wrong_pin":
        pin = "a" * 64
    if failure == "wrong_uid":
        lab.uid = str(uuid4())
    if failure == "existing":
        lab.conflict = True
    if failure == "uncertain":
        lab.fail_after = 1
    create = ["ha-infra", "create", *args, *receipt, "--confirm", pin]
    assert source.main(create) == 1
    if failure == "uncertain":
        assert len(lab.live) == 1 and Path(receipt[-1]).is_file()
        assert source.main(create) == 1
        assert source.main(["ha-infra", "status", *args, *receipt]) == 1
    else:
        assert not lab.live


@pytest.mark.parametrize("drift", ["uid", "spec", "pending", "switch", "deleting", "observer", "stale"])
def test_handoff_stops_on_drift(command: tuple, drift: str, tmp_path: Path) -> None:
    lab, args, receipt, pin = command
    assert source.main(["ha-infra", "create", *args, *receipt, "--confirm", pin]) == 0
    lab.provision()
    target = lab.live["platform-db"]
    if drift == "uid":
        target["metadata"]["uid"] = str(uuid4())
    if drift == "spec":
        target["spec"]["postgresql"]["synchronous"]["dataDurability"] = "preferred"
    if drift == "pending":
        lab.live["platform-storage"]["status"]["phase"] = "Pending"
    if drift == "switch":
        target["status"]["targetPrimary"] = "platform-db-2"
    if drift == "deleting":
        target["metadata"]["deletionTimestamp"] = "2027-01-01T00:00:00Z"
    if drift == "observer":
        target["status"]["readyInstances"] = 2
    if drift == "stale":
        target["metadata"]["generation"] = 12
        target["status"]["conditions"][0]["observedGeneration"] = 11
    dest = tmp_path / "site.json"
    assert source.main(["ha-infra", "handoff", *args, *receipt, "--database-oid", "27272",
                        "--verified-failover", "--verified-locking", "--destination", str(dest)]) == 1
    assert not dest.exists()
