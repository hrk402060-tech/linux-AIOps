from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.models.knowledge import KnowledgeSource, KnowledgeSyncRun
from src.services import knowledge_coverage
from test_management_reads import capture_selects as capture_selects


def _run(name: str, key: str, at: datetime, status: str) -> KnowledgeSyncRun:
    return KnowledgeSyncRun(
        id=key, source_name=name, status=status, mode="offline_package",
        started_at=at, finished_at=at + timedelta(seconds=1), message="test",
    )


def test_history_limit_never_hides_another_sources_last_failure_or_success(
    client: TestClient, database_session: Session, selects: list[str],
) -> None:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    previous = now - timedelta(days=6)
    database_session.add_all([
        _run("CNVD", "success", previous, "completed"),
        _run("CNVD", "failure", now - timedelta(days=2), "failed"),
        *(_run("CNNVD", f"noise-{i}", now - timedelta(minutes=i), "completed")
          for i in range(1, 105)),
    ])
    database_session.commit()

    history = client.get("/api/v1/knowledge/sync-runs").json()
    assert len(history) == 100 and all(run["source_name"] == "CNNVD" for run in history)
    selects.clear()
    latest, health = knowledge_coverage.read_health(database_session)
    assert len(selects) <= 2
    assert all("knowledge_sync_runs.message" not in sql for sql in selects)
    assert latest == "completed"
    assert [status for status, _ in health].count("failed") == 1

    coverage = client.get("/api/v1/knowledge/coverage").json()
    source = next(item for item in coverage["sources"] if item["source_name"] == "CNVD")
    assert source["health"] == "failed" and source["has_alert"]
    assert source["latest_sync_status"] == "failed"
    at = datetime.fromisoformat(source["last_success_at"]).replace(tzinfo=timezone.utc)
    assert at == previous + timedelta(seconds=1)
    summary = client.get("/api/v1/dashboard?section=history").json()["knowledge"]
    assert summary["failed_source_count"] == 1
    assert summary["healthy_source_count"] == 1


def test_latest_attempt_has_stable_tie_break_and_retains_legacy_success(
    database_session: Session,
) -> None:
    now = datetime.now(timezone.utc)
    source = database_session.scalar(select(KnowledgeSource).where(KnowledgeSource.name == "CNVD"))
    assert source is not None
    source.last_sync_at = now - timedelta(days=4)
    database_session.add_all([
        _run("CNVD", "failure", now - timedelta(days=2), "failed"),
        _run("CNNVD", "a", now, "failed"),
        _run("CNNVD", "z", now, "completed"),
    ])
    database_session.commit()
    coverage = {item.source_name: item for item in knowledge_coverage.get_coverage(database_session).sources}
    assert coverage["CNVD"].health == "failed"
    assert coverage["CNVD"].last_success_at == source.last_sync_at
    assert coverage["CNNVD"].health == "healthy"
    latest, health = knowledge_coverage.read_health(database_session)
    assert latest == "completed"
    assert sum(status == "failed" for status, _ in health) == 1
