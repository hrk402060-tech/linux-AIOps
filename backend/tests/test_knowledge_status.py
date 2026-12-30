import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.models.knowledge import KnowledgeSyncRun
from src.services import knowledge_sync as sync
from test_management_reads import capture_selects as capture_selects

STATUS = "/api/v1/system/status"
WHEN = datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)


def _run(
    key: str, state: str, minute: int, mode: str = "official_https_api",
) -> KnowledgeSyncRun:
    start = WHEN + timedelta(minutes=minute)
    return KnowledgeSyncRun(
        id=key, source_name="source-" + key, mode=mode, status=state,
        started_at=start, finished_at=None if state == "running" else start + timedelta(seconds=1),
        message="private vendor details",
    )


def _scheduler(client: TestClient) -> dict:
    response = client.get(STATUS)
    assert response.status_code == 200
    assert "private vendor details" not in response.text
    return response.json()["schedulers"]["knowledge"]


def _simulate(client: TestClient, results: list[bool | None | Exception]) -> None:
    stop = asyncio.Event()
    tick = iter((False, True))

    async def wait(*_: object) -> None:
        if next(tick):
            stop.set()

    with (
        patch.object(sync, "_wait", wait),
        patch.object(sync.official_source_sync, "SOURCE_ADAPTERS", {str(i): None for i in range(len(results) - 1)}),
        patch.object(sync, "_sync_official_with_session", side_effect=results[:-1]),
        patch.object(sync, "_sync_openeuler", side_effect=results[-1:]),
    ):
        asyncio.run(sync.run_scheduler(MagicMock(), {}, {}, 14400, stop, client.app.state.scheduler_health))


@pytest.mark.parametrize(("outcomes", "status", "success", "failed"), [
    ([True] * 6, "succeeded", 6, 0),
    ([True, None, True], "succeeded", 2, 0),
    ([True] * 5 + [ValueError("private vendor details")], "partial", 5, 1),
    ([ValueError(), ValueError()], "failed", 0, 2),
    ([None, None], "no_records", None, None),
])
def test_loop_and_observed_round_are_distinct(
    client: TestClient, outcomes: list, status: str, success: int | None, failed: int | None,
) -> None:
    _simulate(client, outcomes)
    scheduler = _scheduler(client)
    assert scheduler["loop_status"] == "running"
    current = scheduler["round"]
    assert current["status"] == status and current["basis"] == "runtime"
    assert (current["success_count"], current["failed_count"]) == (success, failed)
    assert current["unfinished_count"] == (None if success is None else 0)
    assert current["started_at"] <= current["finished_at"]
    if failed:
        assert scheduler["status"] == "error"
        assert client.get(STATUS).json()["health"]["status"] == "degraded"


def test_progress_and_stopped_loop_do_not_erase_last_complete_success(client: TestClient) -> None:
    _simulate(client, [True, True])
    last = _scheduler(client)["last_success_at"]
    assert last
    _simulate(client, [True, RuntimeError()])
    assert _scheduler(client)["last_success_at"] == last
    health = client.app.state.scheduler_health
    health.begin_knowledge_round(3)
    health.observe_knowledge_source(True)
    current = _scheduler(client)["round"]
    assert current["status"] == "running" and current["finished_at"] is None
    assert (current["success_count"], current["failed_count"], current["unfinished_count"]) == (1, 0, 2)
    with patch.dict(client.app.state.scheduler_tasks, {"knowledge": SimpleNamespace(done=lambda: True)}):
        stopped = _scheduler(client)
        assert stopped["loop_status"] == stopped["status"] == "stopped"
        assert stopped["round"]["status"] == "unknown"
        assert stopped["last_success_at"] == last and stopped["last_error_at"]
        assert client.get(STATUS).json()["health"]["status"] == "degraded"


def test_restart_does_not_ascribe_historical_or_manual_writes_to_live_round(
    client: TestClient, database_session: Session, selects: list[str],
) -> None:
    database_session.add_all([
        _run("first", "completed", -10), _run("second", "failed", 1),
        _run("third", "running", 2), _run("offline", "completed", 245, "offline_package"),
        _run("backfill", "completed", 250, "official_history_backfill"),
    ])
    database_session.commit()
    selects.clear()
    scheduler = _scheduler(client)
    queries = [q for q in selects if "knowledge_sync_runs" in q]
    assert 0 < len(queries) <= 2
    assert all("knowledge_sync_runs.message" not in q and "knowledge_advisories" not in q for q in queries)
    assert scheduler["status"] == "waiting" and scheduler["last_success_at"] is None
    assert scheduler["last_source_success_at"] == "2026-12-30T09:50:01+00:00"
    history = scheduler["round"]
    assert history["status"] == "unknown" and history["basis"] == "history"
    assert history["success_count"] is None and history["failed_count"] == 1
    assert history["unfinished_count"] == 1 and history["finished_at"] is None
    assert history["started_at"] == "2026-12-30T10:01:00+00:00"
    _simulate(client, [True, True])
    assert _scheduler(client)["round"]["success_count"] == 2


def test_empty_and_unavailable_history_are_not_zeroes(client: TestClient) -> None:
    current = _scheduler(client)["round"]
    assert current["status"] == "no_records"
    assert all(current[key] is None for key in ("success_count", "failed_count", "unfinished_count"))
    with patch("src.services.knowledge_status.read_history", side_effect=OperationalError("private", {}, Exception())):
        scheduler = _scheduler(client)
        assert scheduler["round"]["status"] == "unknown"
        assert scheduler["round"]["basis"] == "unavailable"
        assert scheduler["round"]["success_count"] is None
        assert client.get(STATUS).json()["health"]["status"] == "degraded"


def test_knowledge_history_requires_knowledge_permission(client: TestClient, selects: list[str]) -> None:
    assert client.get(STATUS, headers={"Authorization": ""}).status_code == 401
    _simulate(client, [True, RuntimeError()])
    restricted = AuthPrincipal("limited", "operator", "user-id", "session", permissions=frozenset({"system:read"}))
    selects.clear()
    with patch("src.auth.require_authenticated", return_value=restricted):
        scheduler = _scheduler(client)
        assert scheduler["loop_status"] == "running" and scheduler["status"] == "error"
        assert "round" not in scheduler and "last_source_success_at" not in scheduler
        assert not any("knowledge_sync_runs" in q for q in selects)
    other = AuthPrincipal("other", "operator", "other", "session", permissions=frozenset({"knowledge:read"}))
    with patch("src.auth.require_authenticated", return_value=other):
        assert client.get(STATUS).status_code == 403


def test_history_counts_only_verified_records_across_local_midnight(
    client: TestClient, database_session: Session,
) -> None:
    # Shanghai 22:00 through 02:00 is one historical period, not a batch.
    before = _run("before", "failed", 239)
    first = _run("first", "completed", 242)
    manual = _run("manual", "completed", 380, "online")
    manual.source_name = first.source_name
    invalid = _run("inverted", "failed", 392)
    invalid.finished_at = invalid.started_at - timedelta(minutes=1)
    database_session.add_all([before, first, manual, invalid])
    database_session.commit()
    current = _scheduler(client)
    assert current["last_success_at"] is None
    assert current["last_source_success_at"] == manual.finished_at.replace(tzinfo=timezone.utc).isoformat()
    history = current["round"]
    assert history["basis"] == "history" and history["status"] == "unknown"
    assert history["success_count"] == 2 and history["failed_count"] is None
    assert history["finished_at"] is None
    assert history["started_at"] == "2026-12-30T14:02:00+00:00"


def test_missing_loop_is_unknown_and_cannot_mark_an_incomplete_round_running(client: TestClient) -> None:
    state = client.app.state
    state.scheduler_health.begin_knowledge_round(2)
    state.scheduler_health.observe_knowledge_source(True)
    with patch.dict(state.scheduler_tasks, {}, clear=True):
        result = client.get(STATUS).json()
        scheduler = result["schedulers"]["knowledge"]
        assert scheduler["loop_status"] == scheduler["round"]["status"] == "unknown"
        assert result["health"]["status"] == "degraded"
    assert _scheduler(client)["round"]["status"] == "running"


def test_history_failure_keeps_verified_progress_and_does_not_disclose_errors(client: TestClient) -> None:
    _simulate(client, [True, RuntimeError()])
    with patch("src.services.knowledge_status.read_history", side_effect=OperationalError("private", {}, Exception())):
        response = client.get(STATUS)
        assert response.status_code == 200 and "private" not in response.text
        status = response.json()
        scheduler = status["schedulers"]["knowledge"]
        assert scheduler["last_source_success_at"] is None
        assert scheduler["round"]["status"] == "partial"
        assert scheduler["round"]["success_count"] == scheduler["round"]["failed_count"] == 1
        assert status["diagnostic_scheduler"]["counts_available"] is True
        assert status["health"]["status"] == "degraded"
