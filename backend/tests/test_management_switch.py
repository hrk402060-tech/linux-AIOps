import importlib
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
try:
    recovery = importlib.import_module("management_recovery")
finally:
    sys.path.pop(0)


def snapshot() -> dict:
    return {"id": "1" * 32, "active": "a", "pending": "new", "web": "gateway", "phase": "ready",
            "slots": {"a": {"api": "old-api", "db": "old-db"}, "new": {"api": "new-api", "db": "new-db"}}}


def test_pair_is_stopped_before_backup_and_restarted_as_one_site(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = snapshot()
    state["replicas"] = 2
    state["slots"]["a"]["peer"] = "second"
    calls = []
    monkeypatch.setattr(recovery, "verify_container", Mock())
    monkeypatch.setattr(recovery, "validate_db", Mock())
    monkeypatch.setattr(recovery, "wait_api", Mock())
    monkeypatch.setattr(recovery, "wait_web", Mock())
    monkeypatch.setattr(recovery, "docker", lambda *args: calls.append((args[0], args[-1])))

    def backup(*_args: object) -> dict:
        assert calls == [("stop", "gateway"), ("stop", "old-api"), ("stop", "second")]
        return {"manifest_sha256": "1" * 64, "revision": "61", "tables": 84, "rows": 34}

    monkeypatch.setattr(recovery, "backup", backup)
    recovery.create_backup(tmp_path, state, tmp_path / "backup", Mock(), Mock())
    assert calls[-3:] == [("start", "old-api"), ("start", "second"), ("start", "gateway")]


def test_incomplete_pair_blocks_cutover_before_old_site_is_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = snapshot()
    state["replicas"] = 2
    state["slots"]["a"]["peer"] = "second"
    pause = Mock()
    monkeypatch.setattr(recovery, "pause", pause)
    monkeypatch.setattr(recovery, "validate_db", Mock())
    monkeypatch.setattr(recovery, "verify_container", Mock())
    monkeypatch.setattr(recovery, "serve", Mock())
    monkeypatch.setattr(recovery, "clear_sessions", Mock())
    with pytest.raises(ValueError, match="replica"):
        recovery.switch(tmp_path, state, "pending", "new", Mock(), Mock())
    pause.assert_not_called()


def test_switch_requires_confirmation_for_this_exact_candidate(tmp_path, monkeypatch):
    state = snapshot()
    perform = Mock()
    monkeypatch.setattr(recovery, "serve", perform)
    with pytest.raises(ValueError):
        recovery.switch(tmp_path, state, "pending", "other", Mock(), Mock())
    perform.assert_not_called()
    assert state["active"] == "a"


def test_bad_restore_metadata_does_not_allocate_a_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = snapshot()
    state.pop("pending")
    state["id"] = "1" * 32
    (tmp_path / "private.json").write_text("{}")
    (tmp_path / "manifest.json").write_text("{}")
    allocated = Mock(side_effect=AssertionError("unexpected database creation"))
    monkeypatch.setattr(recovery, "provision_db", allocated)
    with pytest.raises(ValueError):
        recovery.prepare_restore(tmp_path, state, tmp_path, "0" * 64, Mock())
    allocated.assert_not_called()


def test_failed_activation_restarts_original_backend_and_preserves_target(tmp_path, monkeypatch):
    state = snapshot()
    seen = []
    monkeypatch.setattr(recovery, "verify_container", Mock())
    monkeypatch.setattr(recovery, "stop", Mock())
    monkeypatch.setattr(recovery, "validate_db", Mock())
    monkeypatch.setattr(recovery, "clear_sessions", Mock())

    def serve(home, current, slot, gateway):
        seen.append(slot)
        if slot == "new":
            raise RuntimeError("not ready")

    monkeypatch.setattr(recovery, "serve", serve)
    with pytest.raises(RuntimeError, match="not ready"):
        recovery.switch(tmp_path, state, "pending", "new", Mock(), Mock())
    assert seen == ["new", "a"]
    assert state["phase"] == "ready"
    assert state["active"] == "a" and state["pending"] == "new"
