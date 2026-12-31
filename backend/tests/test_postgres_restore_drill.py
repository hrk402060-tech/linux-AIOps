import hashlib
import importlib.util
from pathlib import Path

import pytest


path = Path(__file__).resolve().parents[2] / "scripts" / "postgres_restore_drill.py"
spec = importlib.util.spec_from_file_location("drill", path)
assert spec is not None and spec.loader is not None
drill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drill)


def test_restore_compares_each_relation_and_reports_only_counts() -> None:
    counts = {"alembic_version": 1, "users": 2, "platform_data_jobs": 7}
    result = drill.compare("20261231_61", counts, counts)
    assert result == {"revision": "20261231_61", "tables": 3, "rows": 10}
    with pytest.raises(ValueError, match="counts"):
        drill.compare("20261231_61", counts, {**counts, "users": 1, "platform_data_jobs": 8})
    with pytest.raises(ValueError, match="counts"):
        drill.compare("20261231_61", counts, {**counts, "missing": 0})
    with pytest.raises(ValueError, match="revision"):
        drill.compare("20261231_60", counts, counts)


def test_reject_wrong_archive_before_starting_any_container(tmp_path: Path) -> None:
    archive = tmp_path / "check.dump"
    raw = b"PGDMP" + bytes(128)
    archive.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    with archive.open("rb") as stream:
        drill.check_archive(stream, digest)
        assert stream.tell() == 0
    archive.write_bytes(raw[:-1])
    with archive.open("rb") as stream, pytest.raises(ValueError, match="digest"):
        drill.check_archive(stream, digest)
    archive.write_bytes(b"not a postgres archive")
    with archive.open("rb") as stream, pytest.raises(ValueError, match="format"):
        drill.check_archive(stream, hashlib.sha256(archive.read_bytes()).hexdigest())


@pytest.mark.parametrize("bad", [{}, {"users": 1}, {"a": -1}, {"a": True}, {"a": 2.5}])
def test_incomplete_or_invalid_source_inventory_fails(bad: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="inventory"):
        drill.inventory(bad)
