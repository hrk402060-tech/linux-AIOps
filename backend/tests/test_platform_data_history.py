"""Manual job history retention is independent of monitoring retention."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import Column, ForeignKey, MetaData, String, Table, event, select
from sqlalchemy.orm import Session

from src.models.cmdb import CmdbChangeAudit
from src.models.monitoring import MonitoringSnapshot
from src.models.platform_data import PlatformDataJob as Job
from src.services import platform_data, platform_data_history as history, platform_data_worker as worker
from test_platform_data import _asset, _snapshot

PATH = "/api/v1/system/data-jobs"
PREVIEW = f"{PATH}/preview"
MANUAL = {"kind": "cleanup", "confirmation": "delete"}
NOW = datetime.now(timezone.utc).replace(microsecond=0)


@pytest.fixture(autouse=True)
def freeze_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_data, "_now", lambda: NOW)


def _job(db: Session, kind: str, age: int, **overrides: object) -> str:
    finished = NOW - timedelta(days=age)
    values = {"id": str(uuid4()), "kind": kind, "status": "completed", "operator_username": "test",
              "created_at": finished - timedelta(minutes=2), "started_at": finished - timedelta(minutes=1),
              "finished_at": finished, "parameters": {}, "result": {}}
    item = Job(**{**values, **overrides})
    db.add(item)
    return item.id


def _preview(client: TestClient, scope: str, days: int = 30) -> dict[str, object]:
    response = client.get(PREVIEW, params={"scope": scope, "retention_days": days})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    result = response.json()
    assert result["scope"] == scope and result["retention_days"] == days
    assert len(result["counts"]) == 1 and result["counts"][0]["resource"] == scope
    assert result["counts"][0]["count"] == result["total"]
    return result


def _enqueue(client: TestClient, preview: dict[str, object]) -> str:
    response = client.post(PATH, json={**MANUAL, "preview": preview})
    assert response.status_code == 202
    body = response.json()
    assert body["kind"] == "cleanup" and body["result"]["scope"] == preview["scope"]
    return body["id"]


def _run(client: TestClient, db: Session, identifier: str) -> Job:
    state = client.app.state
    assert worker.run_one(state.session_factory, state.runtime_settings, state.credential_vault)
    db.expire_all()
    item = db.get(Job, identifier)
    assert item
    return item


def test_cleanup_history_preserves_protected_rows_and_audits(client: TestClient, database_session: Session) -> None:
    db = database_session
    asset = _asset(db)
    _snapshot(db, asset, 800)
    _snapshot(db, asset, 700)
    old = _job(db, "cleanup", 900)
    protected = [
        _job(db, "cleanup", 31), _job(db, "cleanup", 800, status="failed"),
        _job(db, "cleanup", 850, status="running", finished_at=None),
        _job(db, "cleanup", 860, status="completed", finished_at=None),
        _job(db, "cleanup", 810, active_key="other"),
        _job(db, "cleanup", 820, lease_token=str(uuid4())),
        _job(db, "cleanup", 830, error_code="interrupted"),
        _job(db, "backup", 810), _job(db, "verify_backup", 880),
    ]
    db.flush()
    platform_data.audit(db, db.get(Job, old), "completed")
    db.commit()
    preview = _preview(client, "cleanup_runs")
    assert preview["total"] == 1 and old not in str(preview)
    queued = _enqueue(client, preview)
    assert db.get(Job, old) and "cutoff_at" not in db.get(Job, queued).parameters
    original = client.get(PREVIEW).json()
    assert "scope" not in original and original["total"] == 1
    result = _run(client, db, queued)
    assert result.status == "completed" and result.result["total"] == 1
    assert result.result["scope"] == "cleanup_runs"
    assert db.get(Job, old) is None and all(db.get(Job, key) is not None for key in protected)
    assert len(db.scalars(select(MonitoringSnapshot)).all()) == 2
    assert db.scalar(select(CmdbChangeAudit).where(CmdbChangeAudit.entity_id == old)) is not None
    entries = client.get(PATH + "?category=cleanup").json()["items"]
    assert all(row["kind"] == "cleanup" for row in entries) and entries[0]["id"] == queued
    assert _preview(client, "cleanup_runs")["total"] == 0


def test_verifications_keep_latest_per_backup_even_if_expired(
    client: TestClient, database_session: Session, tmp_path: Path,
) -> None:
    db = database_session
    artifact = tmp_path / "original.aiops"
    artifact.write_bytes(b"unchanged")
    protected, disposable = [], []
    for age in [900, 800]:
        source = _job(db, "backup", age, artifact_directory=str(tmp_path), result={"filename": artifact.name})
        settings = {"parameters": {"backup_job_id": source}, "artifact_directory": str(tmp_path)}
        disposable.append(_job(db, "verify_backup", age - 10, **settings))
        protected.extend([source, _job(db, "verify_backup", 300, **settings),
                          _job(db, "verify_backup", 90, status="failed", **settings)])
    protected.extend([_job(db, "verify_backup", 760), _job(db, "verify_backup", 750),
                      _job(db, "cleanup", 750), _job(db, "cleanup", 600)])
    for invalid in ("absent-id", protected[-1]):
        protected.extend(_job(db, "verify_backup", day, parameters={"backup_job_id": invalid})
                         for day in (100, 200))
    db.commit()
    preview = _preview(client, "verification_runs")
    assert preview["total"] == 2
    result = _run(client, db, _enqueue(client, preview))
    assert result.status == "completed" and result.result["counts"] == preview["counts"]
    assert all(db.get(Job, key) is None for key in disposable)
    assert all(db.get(Job, key) is not None for key in protected)
    assert artifact.read_bytes() == b"unchanged"


def test_history_binding_and_input_limits(client: TestClient, database_session: Session) -> None:
    for query in ["scope=all", "scope=cleanup_runs&retention_days=29", "scope=verification_runs&retention_days=3651",
                  "retention_days=30", "scope=cleanup_runs&retention_days=1.5"]:
        assert client.get(f"{PREVIEW}?{query}").status_code == 422
    assert client.get(PREVIEW + "?scope=cleanup_runs").json()["retention_days"] == 365
    empty = _preview(client, "cleanup_runs", 3650)
    assert client.post(PATH, json={**MANUAL, "preview": empty}).status_code == 409
    for day in [70, 30, 10]:
        _job(database_session, "cleanup", day)
    database_session.commit()
    preview = _preview(client, "cleanup_runs")
    assert preview["total"] == 1
    for altered in [{"retention_days": 31}, {"scope": "verification_runs"}, {"scope": None},
                    {"total": 2}, {"counts": []}, {"confirmation_token": "a" * 64}]:
        assert client.post(PATH, json={**MANUAL, "preview": {**preview, **altered}}).status_code in (409, 422)
    other = platform_data.preview(database_session, client.app.state.runtime_settings, "other", "another-id",
                                  scope="cleanup_runs", retention_days=30)
    assert client.post(PATH, json={**MANUAL, "preview": other}).status_code == 409
    with patch.object(platform_data, "_now", return_value=NOW + timedelta(minutes=5)):
        assert client.post(PATH, json={**MANUAL, "preview": preview}).status_code == 409
    client.headers.pop("Authorization", None)
    assert client.get(PREVIEW + "?scope=cleanup_runs").status_code == 401


@pytest.mark.parametrize("stage", ["before_enqueue", "before_execution", "queue_expired"])
def test_same_count_different_targets_or_expired_queue_fails_closed(
    client: TestClient, database_session: Session, stage: str,
) -> None:
    db = database_session
    old = _job(db, "cleanup", 800)
    newer = _job(db, "cleanup", 700)
    db.commit()
    preview = _preview(client, "cleanup_runs")
    assert preview["total"] == 1
    if stage != "before_enqueue":
        queued = _enqueue(client, preview)
    if stage != "queue_expired":
        db.get(Job, old).finished_at = NOW - timedelta(days=500)
        db.commit()
    if stage == "before_enqueue":
        assert client.post(PATH, json={**MANUAL, "preview": preview}).status_code == 409
    else:
        now = NOW + timedelta(minutes=6) if stage == "queue_expired" else NOW
        with patch.object(platform_data, "_now", return_value=now):
            assert _run(client, db, queued).status == "failed"
    assert db.get(Job, old) and db.get(Job, newer)


def test_manual_history_does_not_postpone_or_expand_scheduler(client: TestClient, database_session: Session) -> None:
    db = database_session
    for age in [700, 600]:
        _job(db, "cleanup", age)
    db.commit()
    assert _run(client, db, _enqueue(client, _preview(client, "cleanup_runs"))).status == "completed"
    settings = {"retention_days": 7, "auto_cleanup_enabled": True, "cleanup_interval_hours": 24}
    with patch.object(platform_data, "policy", return_value=settings):
        state = client.app.state
        worker.enqueue_scheduled(state.session_factory, state.runtime_settings)
    scheduled = db.scalar(select(Job).where(Job.status == "queued"))
    assert scheduled is not None and scheduled.kind == "cleanup"
    assert scheduled.parameters["retention_days"] == 7 and "cutoff_at" in scheduled.parameters
    assert "scope" not in scheduled.parameters


def test_unexpected_cascade_references_do_not_modify_records(client: TestClient, database_session: Session) -> None:
    db = database_session
    old = _job(db, "cleanup", 100)
    _job(db, "cleanup", 90)
    db.commit()
    queued = _enqueue(client, _preview(client, "cleanup_runs"))
    metadata = MetaData()
    Table(Job.__tablename__, metadata, autoload_with=db.get_bind())
    related = Table("history_reference", metadata, Column("ref", String(36), ForeignKey(
        "platform_data_jobs.id", ondelete="CASCADE"), primary_key=True))
    related.create(db.get_bind())
    db.execute(related.insert().values(ref=old))
    db.commit()
    item = _run(client, db, queued)
    assert item.status == "failed" and item.error_code == "history_reference_present"
    assert db.get(Job, old) is not None and db.scalar(select(related.c.ref)) == old


@pytest.mark.parametrize("batch_size", [1, 500])
def test_expiry_after_first_batch_rolls_back_every_delete(
    client: TestClient, database_session: Session, monkeypatch: pytest.MonkeyPatch, batch_size: int,
) -> None:
    db = database_session
    ids = [_job(db, "cleanup", day) for day in (120, 100, 80)]
    db.commit()
    queued = _enqueue(client, _preview(client, "cleanup_runs"))
    engine = db.get_bind()
    monkeypatch.setattr(history, "BATCH", batch_size)
    count = 0
    monkeypatch.setattr(platform_data, "_now", lambda: NOW + timedelta(minutes=6 if count else 0))

    def after_sql(_conn: object, _cursor: object, sql: str, *_args: object) -> None:
        nonlocal count
        if sql.startswith("DELETE FROM platform_data_jobs"):
            count += 1

    event.listen(engine, "after_cursor_execute", after_sql)
    try:
        item = _run(client, db, queued)
    finally:
        event.remove(engine, "after_cursor_execute", after_sql)
    assert count == 1 and item.status == "failed" and item.error_code == "history_preview_expired"
    assert all(db.get(Job, key) for key in ids)
