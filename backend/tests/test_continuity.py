"""Synthetic records only: no Docker, network, Kubernetes or system credentials."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from typing import Any
from uuid import UUID

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/continuity.py"
KEYS = ["target", "backup", "restore", "volumes", "workloads", "read_write", "handover"]
Object = dict[str, Any]


def uid(n: int) -> str:
    return str(UUID(int=n))


def when(minutes: int) -> str:
    dt = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def plan(mode: str = "rebuild") -> Object:
    return {
        "mode": mode, "cluster_id": uid(1), "cluster_revision": 7, "batch_id": uid(2),
        "approved_at": when(-20), "expires_at": when(60), "version": "v1.34.2",
        "source_uid": uid(3), "target_uid": uid(4) if mode == "migration" else None,
        "control_plane": 3, "workers": 2, "velero_namespace": "velero",
        "topology": None if mode == "migration" else {
            "name": "new-target", "namespace": "approved", "class_name": "stable",
            "class_uid": uid(5), "worker_class": "ordinary",
        },
        "backup": {"name": "orders-nightly", "uid": uid(6), "storage": "orders-media",
                   "storage_uid": uid(7), "archive_sha256": "a" * 64, "completed_at": when(-60),
                   "expires_at": when(200), "items": 7, "restore_items": 4},
        "namespaces": [{"source": "orders", "source_uid": uid(8), "target": "restore-orders",
                        "volumes": {"orders-data": "b" * 64}, "workloads": {"deployment/orders": 2},
                        "read_sha256": "c" * 64}],
    }


def target(manifest: Object, cluster_digest: str | None) -> Object:
    return {
        "version": manifest["version"], "control_plane_ready": 3, "workers_ready": 2, "etcd_healthy": 3,
        "api_ready": True, "isolated": True, "targets_empty": True, "no_conflicts": True,
        "class_uid": uid(5) if cluster_digest else None, "cluster_sha256": cluster_digest,
        "target_namespaces": {"restore-orders": uid(9)},
    }


def backup(manifest: Object) -> Object:
    return {
        "backup": manifest["backup"], "import_uid": uid(10), "target_storage_uid": uid(11),
        "available": True, "read_only": True, "consistent": True, "phase": "Completed",
        "archive_sha256": manifest["backup"]["archive_sha256"], "snapshot_count": 1,
        "source_namespaces": {"orders": uid(8)}, "warnings": 0, "errors": 0,
        "hooks": 0, "identity_resources": 0, "unapproved_resources": 0, "volumes_portable": True,
    }


def remaining(restore_digest: str) -> list[Object]:
    return [
        {"restore_uid": uid(12), "restore_sha256": restore_digest, "import_uid": uid(10),
         "target_storage_uid": uid(11), "phase": "Completed", "items": 4, "total": 4,
         "warnings": 0, "errors": 0, "skipped": 0, "overwritten": 0, "source_preserved": True},
        {"restore_uid": uid(12), "bound": {"restore-orders": {"orders-data": "b" * 64}},
         "independent_storage": True},
        {"restore_uid": uid(12), "ready": {"restore-orders": {"deployment/orders": 2}},
         "all_available": True},
        {"checks": {"restore-orders": {"read_sha256": "c" * 64, "written_sha256": "d" * 64,
                                       "read_back_sha256": "d" * 64, "cleaned": True}}},
        {"ticket_id": uid(13), "approved": True, "cutover_complete": True, "source_preserved": True,
         "rollback_ready": True, "single_writer": True, "reconciled": True, "business_accepted": True},
    ]


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(root: Path, manifest: Object, evidence: list[Object], code: int, *,
        mutate: Object | None = None, invalid_pin: bool = False) -> Path:
    output = root / f"out-{len(list(root.glob('out-*')))}"
    source = root / "manifest.json"
    source.write_text(json.dumps(manifest))
    pin = previous = digest(source)
    args = [sys.executable, str(SCRIPT), "--output", str(output), "--manifest", str(source),
            "--manifest-sha256", "e" * 64 if invalid_pin else pin]
    for i, facts in enumerate(evidence):
        entry = {"key": KEYS[i], "manifest_sha256": pin, "previous_sha256": previous, "checked_at": when(i - 10),
                 "source_uid": uid(3), "target_uid": uid(4), "facts": facts}
        if i == len(evidence) - 1 and mutate:
            entry.update(mutate)
        receipt = root / f"{i}.json"
        receipt.write_text(json.dumps(entry))
        previous = digest(receipt)
        args += ["--receipt", str(receipt), previous]
    result = subprocess.run(args, capture_output=True, timeout=15)
    assert result.returncode == code, (result.stderr, result.stdout)
    if code == 1:
        assert not output.exists() and result.stderr.startswith(b"Continuity:")
    else:
        assert json.loads(result.stdout)["report_sha256"] == digest(output / "report.json")
    return output


@pytest.mark.parametrize("mode", ["rebuild", "migration"])
def test_staged_contract_requires_all_checks_for_handover(tmp_path: Path, mode: str) -> None:
    manifest = plan(mode)
    start = run(tmp_path, manifest, [], 3)
    cluster = start / "cluster.json"
    assert cluster.exists() == (mode == "rebuild")
    assert not (start / "restore.json").exists()
    if cluster.exists():
        doc = json.loads(cluster.read_bytes())
        assert doc["apiVersion"] == "cluster.x-k8s.io/v1beta2" and doc["kind"] == "Cluster"
        topology = doc["spec"]["topology"]
        assert topology["classRef"]["name"] == "stable"
        assert topology["workers"]["machineDeployments"][0]["replicas"] == 2
    records = [target(manifest, digest(cluster) if cluster.exists() else None), backup(manifest)]
    assert not (run(tmp_path, manifest, records[:1], 3) / "restore.json").exists()
    restore = run(tmp_path, manifest, records, 3) / "restore.json"
    doc = json.loads(restore.read_bytes())
    spec = doc["spec"]
    assert doc["apiVersion"] == "velero.io/v1" and spec["existingResourcePolicy"] == "none"
    assert spec["namespaceMapping"] == {"orders": "restore-orders"} and spec["restorePVs"] is True
    assert {"secrets", "serviceaccounts"} <= set(spec["excludedResources"])
    assert "hooks" not in spec and "pods" not in spec["includedResources"]
    assert uid(3) in str(doc["metadata"]) and uid(4) in str(doc["metadata"])
    records += remaining(digest(restore))
    partial = run(tmp_path, manifest, records[:-1], 3)
    assert {p.name for p in partial.iterdir()} == {"report.json"}
    assert json.loads((partial / "report.json").read_bytes())["completed_at"] is None
    result = run(tmp_path, manifest, records, 0) / "report.json"
    report = json.loads(result.read_bytes())
    assert report["mode"] == mode and report["cluster_revision"] == 7
    assert report["status"] == "verified" and report["completed_at"] == report["steps"][-1]["checked_at"]
    assert [step["key"] for step in report["steps"]] == KEYS
    assert all(step["status"] == "verified" for step in report["steps"])
    assert all(word not in result.read_text(encoding="utf8") for word in ("orders", uid(3), uid(4), "a"*64))


def test_tampering_wrong_cluster_order_and_unknown_fields(tmp_path: Path) -> None:
    manifest = plan("migration")
    run(tmp_path, manifest, [], 1, invalid_pin=True)
    facts = [target(manifest, None)]
    for change in [{"source_uid": uid(4)}, {"target_uid": uid(3)}, {"key": "backup"},
                   {"manifest_sha256": "b" * 64}, {"previous_sha256": "f" * 64}, {"checked_at": when(5)}]:
        run(tmp_path, manifest, facts, 1, mutate=change)
    for change in [{"workers_ready": 1}, {"isolated": 1}, {"etcd_healthy": 0}, {"targets_empty": False}]:
        run(tmp_path, manifest, [{**facts[0], **change}], 1)
    for change in [{"source_uid": uid(4)}, {"target_uid": None}, {"workers": True},
                   {"expires_at": when(-1)}, {"commands": []}, {"backup": {**manifest["backup"], "expires_at": when(-2)}}]:
        run(tmp_path, {**manifest, **change}, [], 1)
    for name in ("*", "kube-system", "default", "velero", "orders", " ../other"):
        run(tmp_path, {**manifest, "namespaces": [{**manifest["namespaces"][0], "target": name}]}, [], 1)


def test_backup_checks_before_restore_and_reject_conflicting_result(tmp_path: Path) -> None:
    manifest = plan("migration")
    start = [target(manifest, None), backup(manifest)]
    for change in [{"hooks": 1}, {"errors": False}, {"warnings": 1}, {"read_only": False}, {"available": False},
                   {"identity_resources": 1}, {"archive_sha256": "a" * 63}, {"source_namespaces": {"orders": uid(4)}}]:
        run(tmp_path, manifest, [start[0], {**start[1], **change}], 1)
    result = run(tmp_path, manifest, start, 3)
    evidence = start + remaining(digest(result / "restore.json"))
    for index, change in [(2, {"import_uid": uid(99)}), (2, {"overwritten": 1}), (3, {"bound": {}}),
                          (4, {"ready": {"restore-orders": {"deployment/orders": 1}}}),
                          (5, {"checks": {}}), (6, {"rollback_ready": False}), (6, {"single_writer": False})]:
        run(tmp_path, manifest, [*evidence[:index], {**evidence[index], **change}], 1)


def test_multiple_stateless_namespaces_and_rebuilt_target_drift(tmp_path: Path) -> None:
    manifest = plan()
    manifest["namespaces"][0]["volumes"] = {}
    manifest["namespaces"].append({**manifest["namespaces"][0], "source": "billing",
                                    "source_uid": uid(20), "target": "new-billing"})
    initial = run(tmp_path, manifest, [], 3)
    facts = target(manifest, digest(initial / "cluster.json"))
    facts["target_namespaces"]["new-billing"] = uid(21)
    media = backup(manifest)
    media["source_namespaces"]["billing"] = uid(20)
    media["snapshot_count"] = 0
    run(tmp_path, manifest, [facts, media], 1, mutate={"target_uid": uid(77)})
    run(tmp_path, manifest, [facts, media], 1, mutate={"checked_at": when(-15)})
    output = run(tmp_path, manifest, [facts, media], 3)
    spec = json.loads((output / "restore.json").read_bytes())["spec"]
    assert spec["namespaceMapping"] == {"orders": "restore-orders", "billing": "new-billing"}
    assert not spec["includeClusterResources"] and not spec["restorePVs"]
    assert not set(spec["includedResources"]).intersection({"persistentvolumes", "persistentvolumeclaims"})


def test_actual_platform_reader_checks_both_reports_and_pins(tmp_path: Path) -> None:
    from src.services.kubernetes_continuity import status

    for mode in ("migration", "rebuild"):
        manifest = plan(mode)
        generated = run(tmp_path, manifest, [], 3)
        cluster_digest = digest(generated / "cluster.json") if mode == "rebuild" else None
        records = [target(manifest, cluster_digest), backup(manifest)]
        package = run(tmp_path, manifest, records, 3)
        records += remaining(digest(package / "restore.json"))
        report = run(tmp_path, manifest, records, 0) / "report.json"
        folder = tmp_path / uid(1) / ".continuity" / mode
        folder.mkdir(parents=True)
        (folder / "report.json").write_bytes(report.read_bytes())
        (folder / "manifest.sha256").write_text(digest(tmp_path / "manifest.json"))
        (folder / "report.sha256").write_text(digest(report))
        assert status(str(tmp_path), uid(1), 7)["status"] == ("partial" if mode == "migration" else "verified")
    assert status(str(tmp_path), uid(1), 8)["status"] == "error"
    (folder / "report.json").write_bytes(b"{}")
    assert status(str(tmp_path), uid(1), 7)["status"] == "error"
