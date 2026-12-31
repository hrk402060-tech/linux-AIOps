import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from test_kubernetes_clusters_api import BASE, create

pytest_plugins = ("test_kubernetes_clusters_api",)


def sample(root: Path, cluster_id: str, revision: int = 1) -> tuple[Path, Path, str]:
    source = root / "offline"
    source.mkdir()
    media = []
    for name in ("control", "worker", "orders"):
        data = name.encode() * 4096
        (source / f"{name}.img").write_bytes(data)
        media.append({"id": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    record = {
        "schema": 1, "cluster_id": cluster_id, "cluster_revision": revision, "bundle_id": str(uuid4()),
        "state": "offline", "nodes": [
            {"id": "cp", "control_plane": True, "etcd": True, "disks": ["control"]},
            {"id": "node", "control_plane": False, "etcd": False, "disks": ["worker"]},
        ],
        "volumes": ["orders"], "media": media,
    }
    inventory = root / "inventory.json"
    inventory.write_text(json.dumps(record), encoding="utf8")
    return source, inventory, hashlib.sha256(inventory.read_bytes()).hexdigest()


def test_offline_roundtrip_and_restore_protection(tmp_path: Path) -> None:
    from src.services.kubernetes_cold_media import archive, restore, verify
    source, inventory, pin = sample(tmp_path, str(uuid4()))
    bundle, target = tmp_path / "bundle", tmp_path / "restored"
    report = archive(source, inventory, pin, bundle)
    assert report["restored_at"] is None and report["node_count"] == 2
    assert report["disk_count"] == 2 and report["volume_count"] == 1
    verify(bundle, pin)
    result = restore(bundle, pin, target)
    assert result["restored_at"] and result["bundle_id"] == report["bundle_id"]
    for image in source.iterdir():
        assert (target / "media" / image.name).read_bytes() == image.read_bytes()
    with pytest.raises(FileExistsError):
        restore(bundle, pin, target)
    with pytest.raises(ValueError):
        restore(bundle, "0" * 64, tmp_path / "untrusted")
    (bundle / "media" / "orders.img").write_bytes(b"wrong!" * 4096)
    with pytest.raises(ValueError):
        restore(bundle, pin, tmp_path / "corrupted")
    assert not (tmp_path / "corrupted").exists()


@pytest.mark.parametrize("problem", ["missing", "extra", "duplicate", "offline", "etcd", "control",
                                     "wrong_size", "path", "unassigned", "hardlink", "no_volumes", "bool_size"])
def test_reject_incomplete_set(tmp_path: Path, problem: str) -> None:
    from src.services.kubernetes_cold_media import archive
    source, inventory, _ = sample(tmp_path, str(uuid4()))
    record = json.loads(inventory.read_bytes())
    if problem == "missing":
        (source / "worker.img").unlink()
    elif problem == "extra":
        (source / "new.img").write_bytes(b"extra")
    elif problem == "duplicate":
        record["nodes"][1]["disks"] = ["control"]
    elif problem == "offline":
        record["state"] = "running"
    elif problem == "etcd":
        record["nodes"][0]["etcd"] = False
    elif problem == "control":
        record["nodes"][0]["control_plane"] = False
    elif problem == "wrong_size":
        record["media"][0]["size"] += 1
    elif problem == "path":
        record["nodes"][0]["disks"][0] = record["media"][0]["id"] = "../control"
    elif problem == "unassigned":
        record["volumes"] = []
    elif problem == "hardlink":
        os.link(source / "control.img", tmp_path / "alias")
    elif problem == "no_volumes":
        del record["volumes"]
    elif problem == "bool_size":
        record["media"][0]["size"] = True
    inventory.write_text(json.dumps(record), encoding="utf8")
    with pytest.raises((ValueError, OSError)):
        archive(source, inventory, hashlib.sha256(inventory.read_bytes()).hexdigest(), tmp_path / "output")
    assert not (tmp_path / "output").exists()


def test_cold_report_is_bound_to_approved_inventory_and_revision(kclient: TestClient, tmp_path: Path) -> None:
    cluster = create(kclient)
    url = f"{BASE}/clusters/{cluster['id']}/backups/cold-recovery?expected_revision={cluster['revision']}"
    root = tmp_path / "reports"
    kclient.app.state.runtime_settings.kubernetes_backup_root = str(root)
    response = kclient.get(url)
    assert response.status_code == 200
    assert response.json()["status"] == "unconfigured" and response.json()["report"] is None
    from src.services.kubernetes_cold_media import archive, restore
    source, inventory, pin = sample(tmp_path, cluster["id"], cluster["revision"])
    bundle = tmp_path / "bundle"
    result = archive(source, inventory, pin, bundle)
    directory = root / cluster["id"] / ".cold-recovery"
    directory.mkdir(parents=True)
    receipt, approval = directory / "report.json", directory / "inventory.sha256"
    receipt.write_bytes((bundle / "report.json").read_bytes())
    assert kclient.get(url).json()["status"] == "invalid"
    approval.write_text(pin + "\n")
    response = kclient.get(url)
    assert response.json()["status"] == "archived" and response.headers["cache-control"] == "no-store"
    assert "orders" not in response.text and "cluster_id" not in response.json()["report"]
    restored = restore(bundle, pin, tmp_path / "target")
    receipt.write_bytes((tmp_path / "target" / "report.json").read_bytes())
    assert kclient.get(url).json()["status"] == "restored"
    for invalid in ({"cluster_revision": 999}, {"cluster_id": str(uuid4())}, {"disk_count": 1},
                    {"node_count": True}, {"restored_at": "2000-01-01T00:00:00Z"}, {"details": "text"}):
        receipt.write_text(json.dumps({**restored, **invalid}))
        assert kclient.get(url).json()["status"] == "invalid"
    receipt.write_text(json.dumps(result))
    approval.write_text("0" * 64)
    assert kclient.get(url).json()["report"] is None
    assert kclient.get(url.split("?")[0] + "?expected_revision=999").status_code == 409
    kclient.cookies.clear()
    assert kclient.get(url).status_code in (401, 403)


def test_copy_interrupted_never_commits_receipt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.services import kubernetes_cold_media as tool
    source, inventory, pin = sample(tmp_path, str(uuid4()))
    output = tmp_path / "partial"
    with monkeypatch.context() as patch:
        def failed_sync(fd: int) -> None:
            raise OSError("simulated interruption")
        patch.setattr(tool.os, "fsync", failed_sync)
        with pytest.raises(OSError, match="simulated interruption"):
            tool.archive(source, inventory, pin, output)
    assert output.exists() and not (output / "report.json").exists()
    with pytest.raises(FileExistsError):
        tool.archive(source, inventory, pin, output)
    assert (source / "control.img").read_bytes() == b"control" * 4096


def test_receipt_and_approved_inventory_must_agree(tmp_path: Path) -> None:
    from src.services.kubernetes_cold_media import archive, restore
    source, inventory, pin = sample(tmp_path, str(uuid4()))
    bundle = tmp_path / "archive"
    report = archive(source, inventory, pin, bundle)
    dest = tmp_path / "target"
    (bundle / "report.json").write_text(json.dumps({**report, "byte_size": report["byte_size"] + 1}))
    with pytest.raises(ValueError, match="receipt"):
        restore(bundle, pin, dest)
    assert not dest.exists()


def test_no_output_inside_inputs_and_no_restore_chaining(tmp_path: Path) -> None:
    from src.services.kubernetes_cold_media import archive, restore
    source, inventory, pin = sample(tmp_path, str(uuid4()))
    with pytest.raises(ValueError, match="overlapping"):
        archive(source, inventory, pin, source / "also-source")
    output = tmp_path / "bundle"
    archive(source, inventory, pin, output)
    with pytest.raises(ValueError, match="overlapping"):
        restore(output, pin, output / "extra")
    restore(output, pin, tmp_path / "restored")
    with pytest.raises(ValueError, match="original archive"):
        restore(tmp_path / "restored", pin, tmp_path / "duplicate")
