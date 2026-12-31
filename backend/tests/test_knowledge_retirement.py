from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.models.knowledge import KnowledgeSource, KnowledgeSyncRun
from src.services import knowledge, knowledge_coverage

NAME = "Anolis Security Advisories"
BASE = "/api/v1/knowledge"


def test_new_install_does_not_register_retired_source(client: TestClient, database_session: Session) -> None:
    for _ in range(2):
        knowledge.ensure_sources(database_session)
    assert database_session.scalar(select(KnowledgeSource).where(KnowledgeSource.name == NAME)) is None
    rows = client.get(f"{BASE}/sources").json()
    assert len(rows) == 9 and all(row["provider"] != "OpenAnolis" for row in rows)
    assert client.get(f"{BASE}/summary").json()["source_count"] == len(rows)
    coverage = client.get(f"{BASE}/coverage").json()["sources"]
    assert {row["source_name"] for row in coverage} == {row["name"] for row in rows}


def test_legacy_retirement_retains_history_without_current_failure(
    client: TestClient, database_session: Session,
) -> None:
    session = database_session
    now = datetime.now(timezone.utc)
    prior = session.scalar(select(KnowledgeSource).where(KnowledgeSource.name == NAME))
    if prior is None:
        prior = KnowledgeSource(id="old-anolis", name=NAME, provider="OpenAnolis",
                                sync_mode="vendor_official_api", enabled=True, schedule="0 2 * * *")
        session.add(prior)
        session.flush()
    previous_id = prior.id
    session.add_all([
        KnowledgeSyncRun(id="legacy", source_id=previous_id, source_name=NAME, status="failed",
                         mode="online", message="HTTP 403", started_at=now, finished_at=now),
        KnowledgeSyncRun(id="previous", source_name="CNVD", status="completed", mode="offline_package",
                         message="ok", started_at=now-timedelta(hours=2), finished_at=now-timedelta(hours=1)),
    ])
    session.commit()
    for _ in range(2):
        knowledge.ensure_sources(session)
        session.expire_all()
        retired = session.get(KnowledgeSource, previous_id)
        assert retired is not None and not retired.enabled and retired.schedule is None
        assert knowledge.get_source(session, previous_id) is None
        assert not any(item.id == previous_id for item in knowledge.list_sources(session))
    assert client.post(f"{BASE}/sources/{previous_id}/sync").status_code == 404
    assert all(item["source_name"] != NAME for item in client.get(f"{BASE}/coverage").json()["sources"])
    latest, health = knowledge_coverage.read_health(session)
    assert latest == "completed" and len(health) == 9 and all(value != "failed" for value, _ in health)
    rows = client.get(f"{BASE}/sync-runs").json()
    assert [(item["id"], item["source_name"], item["status"]) for item in rows] == [
        ("legacy", NAME, "failed"), ("previous", "CNVD", "completed"),
    ]
