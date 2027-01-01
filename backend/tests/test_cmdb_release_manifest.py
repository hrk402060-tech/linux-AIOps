import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_cmdb_release_manifest_is_scoped_to_snapshot_and_ingest() -> None:
    scope = json.loads((ROOT / "deploy/cmdb-snapshot.json").read_bytes())
    assert scope["backend"] == [
        "backend/src/services/cmdb_context.py",
        "backend/src/services/alerts.py",
    ]
    assert "COPY backend/src ./src" in (ROOT / "backend/Dockerfile").read_text(encoding="utf8").splitlines()
    packaged = {p.relative_to(ROOT).as_posix() for p in (ROOT / "backend/src").rglob("*.py")}
    assert set(scope["backend"]).issubset(packaged)
    assert {
        "backend/tests/test_cmdb_context.py",
        "backend/tests/test_cmdb_context_ingest.py",
        "backend/tests/test_cmdb_release_manifest.py",
        "backend/tests/test_alerts_api.py",
    }.issubset(scope["tests"])
    for name in scope["tests"]:
        path = ROOT / name
        assert path.is_file() and path.resolve().parent == ROOT / "backend/tests"
