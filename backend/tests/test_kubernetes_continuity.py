from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

import pytest

from src.services.kubernetes_cold_recovery import status


CLUSTER = str(uuid4())
KEYS = ["target", "backup", "restore", "volumes", "workloads", "read_write", "handover"]
STAMP = (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat().replace("+00:00", "Z")


def example(mode: str, count: int) -> dict:
    return {
        "cluster_id": CLUSTER, "cluster_revision": 2, "mode": mode,
        "status": "verified" if count == 7 else "partial",
        "completed_at": STAMP if count == 7 else None, "manifest_sha256": "a" * 64,
        "steps": [{"key": key, "label": "operator supplied", "detail": "internal note",
                   "status": "verified" if i < count else "pending",
                   "checked_at": STAMP if i < count else None} for i, key in enumerate(KEYS)],
    }


def save(root: Path, mode: str, record: dict) -> Path:
    dest = root / CLUSTER / ".continuity" / mode
    dest.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(record).encode()
    (dest / "report.json").write_bytes(encoded)
    (dest / "report.sha256").write_text(sha256(encoded).hexdigest())
    (dest / "manifest.sha256").write_text("a" * 64)
    return dest


def test_partial_and_complete_results_do_not_export_private_fields(tmp_path: Path) -> None:
    assert status(str(tmp_path), CLUSTER, 2)["continuity"]["status"] == "not_configured"
    save(tmp_path, "migration", example("migration", 3))
    report = status(str(tmp_path), CLUSTER, 2)
    assert report["status"] == "unconfigured"
    assert report["continuity"]["status"] == "partial"
    assert report["continuity"]["migration"]["steps"][2]["status"] == "verified"
    assert not any(value in str(report) for value in [CLUSTER, "internal note", "operator supplied", "a" * 64])
    save(tmp_path, "migration", example("migration", 7))
    assert status(str(tmp_path), CLUSTER, 2)["continuity"]["status"] == "partial"
    save(tmp_path, "rebuild", example("rebuild", 7))
    assert status(str(tmp_path), CLUSTER, 2)["continuity"]["status"] == "verified"
    assert status(str(tmp_path), CLUSTER, 3)["continuity"]["status"] == "error"


@pytest.mark.parametrize("fault", [
    "id", "mode", "approval", "changed", "missing", "gap", "order", "future", "counts", "leak", "partial",
])
def test_incomplete_or_untrusted_evidence_is_not_verified(tmp_path: Path, fault: str) -> None:
    data = example("migration", 7)
    if fault == "id":
        data["cluster_id"] = str(uuid4())
    elif fault == "mode":
        data["mode"] = "rebuild"
    elif fault == "gap":
        data["steps"][1].update(status="pending", checked_at=None)
    elif fault == "order":
        data["steps"].reverse()
    elif fault == "future":
        data["steps"][-1]["checked_at"] = "2099-01-01T12:00:00Z"
    elif fault == "counts":
        data["steps"].pop()
    elif fault == "leak":
        data["extra"] = "must not echo"
    elif fault == "partial":
        data["status"] = "partial"
    dest = save(tmp_path, "migration", data)
    if fault == "approval":
        (dest / "manifest.sha256").write_text("b" * 64)
    if fault == "changed":
        (dest / "report.json").write_bytes(json.dumps(example("migration", 2)).encode())
    if fault == "missing":
        (dest / "report.sha256").unlink()
    save(tmp_path, "rebuild", example("rebuild", 7))
    view = status(str(tmp_path), CLUSTER, 2)["continuity"]
    assert view["status"] == view["migration"]["status"] == "error"
    assert view["migration"]["steps"] == [] and view["rebuild"]["status"] == "verified"
    assert "must not echo" not in str(view)
