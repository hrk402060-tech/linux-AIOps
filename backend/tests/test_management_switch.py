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
    return {"active": "a", "pending": "new", "web": "gateway", "phase": "ready",
            "slots": {"a": {"api": "old-api", "db": "old-db"}, "new": {"api": "new-api", "db": "new-db"}}}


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
