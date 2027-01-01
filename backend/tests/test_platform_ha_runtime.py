"""A standby never starts application schedulers before both ownership checks pass."""
from contextlib import contextmanager
import os
from pathlib import Path
import sys
from threading import Event
from typing import Iterator
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import platform_ha_runtime as run  # noqa: E402


@pytest.mark.skipif(os.name != "posix", reason="cross-process flock is a Linux deployment requirement")
def test_shared_lease_is_unique_and_is_never_recreated(tmp_path: Path) -> None:
    lock = tmp_path / "lease"
    with pytest.raises(OSError):
        with run.storage_lock(lock):
            pytest.fail("missing initialization marker was silently created")
    lock.touch(mode=0o600)
    with run.storage_lock(lock) as first:
        assert first is not None
        with run.storage_lock(lock) as other:
            assert other is None
    with run.storage_lock(lock) as later:
        assert later is not None
    link = tmp_path / "link"
    link.symlink_to(lock)
    with pytest.raises(OSError):
        with run.storage_lock(link):
            pytest.fail("symlink followed")


@pytest.mark.parametrize("storage,pg", [(False, True), (True, False)])
def test_standby_never_starts_without_both_locks(storage: bool, pg: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    @contextmanager
    def lock(path: Path) -> Iterator[int | None]:
        yield 41 if storage else None

    db = Mock()
    db.execute.return_value.fetchone.return_value = (pg,)
    run_app = Mock(side_effect=AssertionError("standby became a writer"))
    monkeypatch.setattr(run, "storage_lock", lock)
    monkeypatch.setattr(run, "serve", run_app)
    assert run.attempt(db, Event()) is False
    run_app.assert_not_called()


@pytest.mark.parametrize("failure", ["lost_lock", "disconnected", "timeout"])
def test_heartbeat_loss_fences_child_before_unlock(failure: str, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    stop = Event()

    @contextmanager
    def lock(path: Path) -> Iterator[int | None]:
        try:
            yield 47
        finally:
            events.append("released")

    def heartbeat(db: object) -> bool:
        if not events:
            return True
        if failure == "disconnected":
            raise RuntimeError("offline")
        if failure == "timeout":
            stop.wait(2)
        return False

    child = Mock(pid=77)
    child.poll.return_value = None
    child.wait.side_effect = lambda **kwargs: events.append("reaped")
    monkeypatch.setattr(run, "storage_lock", lock)
    monkeypatch.setattr(run, "heartbeat", heartbeat)
    monkeypatch.setattr(run, "launch", lambda fd: events.append("launched") or child)
    monkeypatch.setattr(run, "fence", lambda proc: events.append("stopped") or proc.wait())
    monkeypatch.setattr(run, "INTERVAL", 0.01)
    monkeypatch.setattr(run, "TIMEOUT", 0.2)
    db = Mock()
    db.execute.return_value.fetchone.return_value = (True,)
    try:
        with pytest.raises(RuntimeError):
            run.attempt(db, stop)
    finally:
        stop.set()
    assert events == ["launched", "stopped", "reaped", "released"]


def test_initial_lost_lease_does_not_start_child(monkeypatch: pytest.MonkeyPatch) -> None:
    launch = Mock(side_effect=AssertionError("started without a heartbeat"))
    monkeypatch.setattr(run, "launch", launch)
    monkeypatch.setattr(run, "heartbeat", Mock(return_value=False))
    with pytest.raises(RuntimeError):
        run.serve(Mock(), 37, Event())
    launch.assert_not_called()
