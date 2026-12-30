import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from src.routes import system
from src.services import knowledge_sync as sync, platform_data_worker as worker


def test_dead_scheduler_is_visible_in_both_health_checks(client: TestClient) -> None:
    task = SimpleNamespace(done=lambda: True)
    with patch.dict(client.app.state.scheduler_tasks, {"monitoring": task}):
        assert client.get("/api/health").json() == {"status": "degraded"}
        result = client.get("/api/v1/system/status").json()
        assert result["schedulers"]["monitoring"]["status"] == "stopped"
        assert result["health"]["status"] == "degraded"
    assert client.get("/api/health").json() == {"status": "ok"}


def test_queue_read_error_is_not_an_empty_queue(client: TestClient) -> None:
    session = MagicMock()
    session.scalar.side_effect = [5, OperationalError("private", {}, Exception())]
    state = client.app.state
    with patch.object(state.diagnostic_scheduler_health, "snapshot", return_value={"status": "running"}):
        result = system.read_status(SimpleNamespace(app=client.app), session)
    assert result["health"]["status"] == "degraded"
    counts = result["diagnostic_scheduler"]
    assert counts["counts_available"] is False
    assert all(counts[key] is None for key in ("queued", "running", "retry_wait", "active_slots"))
    assert "private" not in str(result)


def test_knowledge_source_error_does_not_stop_other_sources_or_next_round() -> None:
    from src.services.scheduler_health import SchedulerHealth

    health = SchedulerHealth()
    stop = asyncio.Event()
    rounds = []

    async def tick(*args: object) -> None:
        rounds.append(health.snapshot())
        if len(rounds) == 3:
            stop.set()

    with (
        patch.object(sync, "_wait", tick),
        patch.object(sync.official_source_sync, "SOURCE_ADAPTERS", {"vendor": None}),
        patch.object(sync, "_sync_official_with_session", side_effect=[
            OperationalError("private", {}, Exception()), True,
        ]),
        patch.object(sync, "_sync_openeuler", return_value=True) as later,
    ):
        asyncio.run(sync.run_scheduler(MagicMock(), {}, {}, 60, stop, health))
    assert later.call_count == 2
    assert rounds[1]["knowledge"]["status"] == "error"
    assert rounds[1]["knowledge"]["last_success_at"] is None
    assert rounds[2]["knowledge"]["status"] == "running"
    assert rounds[2]["knowledge"]["last_success_at"]
    assert rounds[2]["knowledge"]["last_error_at"]
    assert "private" not in str(rounds)


def test_failed_enqueue_does_not_block_existing_jobs() -> None:
    stop = asyncio.Event()

    async def wait(*args: object, **kwargs: object) -> None:
        stop.set()
        await args[0]

    with (
        patch.object(worker, "enqueue_scheduled", side_effect=PermissionError),
        patch.object(worker, "run_one") as consume,
        patch.object(worker.asyncio, "wait_for", wait),
    ):
        asyncio.run(worker.run_scheduler(MagicMock(), MagicMock(), MagicMock(), stop))
    consume.assert_called_once()


def test_invalid_cleanup_does_not_block_backup_scheduling() -> None:
    factory = MagicMock()
    factory.return_value.__enter__.return_value.scalar.return_value = None
    with (
        patch.object(worker.platform_data, "policy", return_value={
            "auto_cleanup_enabled": True, "backup_enabled": True,
        }),
        patch.object(worker.platform_data, "enqueue", side_effect=[ValueError(), None]) as enqueue,
    ):
        worker.enqueue_scheduled(factory, MagicMock())
    assert [call.args[2].kind for call in enqueue.call_args_list] == ["cleanup", "backup"]
