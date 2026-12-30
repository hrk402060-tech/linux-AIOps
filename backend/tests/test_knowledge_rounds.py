import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.models.knowledge import KnowledgeSyncRun
from src.services import knowledge_sync as sync
from src.services.scheduler_health import SchedulerHealth
from test_management_reads import capture_selects as capture_selects

STATUS = "/api/v1/system/status"
START = datetime(2026, 12, 30, 13, 59, 59, 489000, timezone.utc)


def status(client: TestClient) -> dict:
    response = client.get(STATUS)
    assert response.status_code == 200 and "sensitive" not in response.text
    return response.json()["schedulers"]["knowledge"]


def restart(client: TestClient) -> dict:
    client.app.state.scheduler_health = SchedulerHealth()
    return status(client)


def simulate(
    client: TestClient, outcomes: list[bool | None | Exception], *, at: datetime = START,
    stop_after: int | None = None, manual: bool = False,
) -> None:
    stop = asyncio.Event()
    state = client.app.state
    steps = iter(enumerate(outcomes, 1))

    def job(*_: object) -> bool | None:
        index, result = next(steps)
        if manual and index == 2:
            with state.session_factory.begin() as session:
                session.add(KnowledgeSyncRun(
                    id="manual", mode="online", status="completed", source_name="0", message="sensitive",
                    started_at=at + timedelta(seconds=1), finished_at=at + timedelta(seconds=2),
                ))
        if index == (stop_after or len(outcomes)):
            stop.set()
        if isinstance(result, Exception):
            raise result
        return result

    async def wait(*_: object) -> None:
        return

    with (
        patch.object(sync, "_wait", wait),
        patch.object(sync.official_source_sync, "SOURCE_ADAPTERS", {str(i): None for i in range(len(outcomes) - 1)}),
        patch.object(sync, "_sync_official_with_session", job),
        patch.object(sync, "_sync_openeuler", job),
        patch("src.services.scheduler_health.datetime") as clock,
    ):
        clock.now.side_effect = [at + timedelta(seconds=2 * i) for i in range(len(outcomes) + 1)]
        asyncio.run(sync.run_scheduler(state.session_factory, {}, {}, 14400, stop, state.scheduler_health))


@pytest.mark.parametrize(("outcomes", "label", "counts", "skipped"), [
    ([True, True], "succeeded", (2, 0, 0), 0),
    ([True, RuntimeError("sensitive"), True, False, False, True], "partial", (3, 3, 0), 0),
    ([False, False], "failed", (0, 2, 0), 0),
    ([True, None], "succeeded", (1, 0, 0), 1),
    ([None, None], "no_records", (None, None, None), 2),
])
def test_real_cycle_survives_restart_hour_boundary_and_concurrent_manual(
    client: TestClient, outcomes: list, label: str, counts: tuple, skipped: int,
) -> None:
    simulate(client, outcomes, manual=True)
    live = status(client)["round"]
    recovered = restart(client)
    latest = recovered["round"]
    assert latest["basis"] == "persisted" and latest["round_id"] == live["round_id"]
    assert latest["status"] == label
    assert latest["started_at"] == START.isoformat()
    assert latest["finished_at"] == (START + timedelta(seconds=2 * len(outcomes))).isoformat()
    assert latest["planned_count"] == len(outcomes) and latest["skipped_count"] == skipped
    assert (latest["success_count"], latest["failed_count"], latest["unfinished_count"]) == counts
    assert recovered["loop_status"] == "running"
    assert recovered["last_source_success_at"] == (START + timedelta(seconds=2)).isoformat()
    assert recovered["last_success_at"] == (latest["finished_at"] if label == "succeeded" else None)
    if label in ("partial", "failed"):
        assert recovered["status"] == "error"
        assert client.get(STATUS).json()["health"]["status"] == "degraded"


def test_interruption_retains_only_observed_progress_and_separate_milestones(client: TestClient) -> None:
    simulate(client, [True, True])
    good = status(client)["last_success_at"]
    simulate(client, [False, True], at=START + timedelta(hours=1))
    error = status(client)["last_error_at"]
    simulate(client, [None], at=START + timedelta(hours=2))
    assert restart(client)["status"] == "error"
    simulate(client, [True, None, True, True], at=START + timedelta(hours=3), stop_after=2)
    active = status(client)["round"]
    assert active["status"] == "running" and active["unfinished_count"] == 2
    result = restart(client)
    last = result["round"]
    assert last["basis"] == "persisted" and last["status"] == "unknown"
    assert last["finished_at"] is None and last["round_id"] == active["round_id"]
    assert (last["success_count"], last["failed_count"], last["skipped_count"], last["unfinished_count"]) == (1, 0, 1, 2)
    assert result["last_success_at"] == good and result["last_error_at"] == error
    assert client.get(STATUS).json()["health"]["status"] == "degraded"
    simulate(client, [True], at=START + timedelta(hours=4))
    restored = restart(client)
    assert restored["last_success_at"] != good and restored["last_error_at"] == error
    assert restored["status"] != "error"


def test_persisted_round_is_not_queried_by_system_only_user(client: TestClient, selects: list[str]) -> None:
    simulate(client, [True, False])
    restart(client)
    restricted = AuthPrincipal("limited", "operator", "id", "session", permissions=frozenset({"system:read"}))
    selects.clear()
    with patch("src.auth.require_authenticated", return_value=restricted):
        accessible = status(client)
    assert "round" not in accessible and "last_source_success_at" not in accessible
    assert not any("knowledge_sync_" in query for query in selects)


def test_late_writes_do_not_regress_or_duplicate_a_round(client: TestClient, database_session: Session) -> None:
    from src.models.knowledge import KnowledgeSyncRound
    from src.services.knowledge_rounds import save_progress

    health = SchedulerHealth()
    first = health.begin_knowledge_round(3)
    second = health.observe_knowledge_source(True)
    third = health.observe_knowledge_source(False)
    last = health.observe_knowledge_source(True)
    factory = client.app.state.session_factory
    for progress in (third, first, second):
        save_progress(factory, progress)
    assert restart(client)["round"]["unfinished_count"] == 1
    for progress in (last, second, last):
        save_progress(factory, progress)
    assert restart(client)["round"]["status"] == "partial"
    assert database_session.scalar(select(func.count()).select_from(KnowledgeSyncRound)) == 1


def test_save_failure_does_not_stop_sources_or_report_a_phantom_completion(client: TestClient) -> None:
    from src.services import knowledge_rounds

    save = knowledge_rounds.save_progress
    calls = 0

    def unreliable(*args: object) -> None:
        nonlocal calls
        calls += 1
        if calls in (1, 4):
            raise OperationalError("sensitive", {}, RuntimeError())
        save(*args)

    with patch.object(knowledge_rounds, "save_progress", unreliable):
        simulate(client, [True, True, True])
    assert calls == 4
    live = status(client)["round"]
    assert live["persistence_failed"] and live["success_count"] == 3
    assert client.get(STATUS).json()["health"]["status"] == "degraded"
    stored = restart(client)["round"]
    assert stored["status"] == "unknown" and stored["success_count"] == 2 and stored["unfinished_count"] == 1


def test_history_read_failure_does_not_hide_saved_round(client: TestClient) -> None:
    simulate(client, [True, True])
    restart(client)
    with patch("src.services.knowledge_status.read_history", side_effect=OperationalError("sensitive", {}, Exception())):
        result = status(client)
        assert result["round"]["basis"] == "persisted" and result["round"]["status"] == "succeeded"
        assert result["last_source_success_at"] is None
        assert client.get(STATUS).json()["health"]["status"] == "degraded"


def test_late_commit_requires_matching_round_and_progress_to_clear_warning(client: TestClient) -> None:
    from src.services.knowledge_rounds import save_progress

    health = client.app.state.scheduler_health
    factory = client.app.state.session_factory
    old = health.begin_knowledge_round(2)
    save_progress(factory, old)
    first = health.begin_knowledge_round(2)
    health.record_persistence(first, failed=True)
    assert status(client)["round"]["persistence_failed"]
    save_progress(factory, first)
    second = health.observe_knowledge_source(True)
    assert second is not None
    health.record_persistence(second, failed=True)
    assert status(client)["round"]["persistence_failed"]
    save_progress(factory, second)
    assert not status(client)["round"].get("persistence_failed")
    last = health.observe_knowledge_source(True)
    assert last is not None
    health.record_persistence(last, failed=True)
    assert status(client)["round"]["persistence_failed"]
    save_progress(factory, last)
    assert not status(client)["round"].get("persistence_failed")


def test_unreadable_round_table_is_not_legacy_history(client: TestClient) -> None:
    with patch("src.services.knowledge_rounds.restore", side_effect=OperationalError("sensitive", {}, Exception())):
        assert status(client)["round"]["basis"] == "unavailable"
        simulate(client, [True, False])
        assert status(client)["round"]["status"] == "partial"
        assert client.get(STATUS).json()["health"]["status"] == "degraded"
