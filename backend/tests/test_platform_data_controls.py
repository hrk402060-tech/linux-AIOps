from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.models.platform_data import PlatformDataJob
from src.services import platform_data, platform_data_cleanup
from test_platform_data import _asset, _snapshot

PATH = "/api/v1/system/data-jobs"
MANUAL = {"kind": "cleanup", "confirmation": "delete"}


def test_storage_categories_paginate_before_limiting_and_keep_legacy_shape(
    client: TestClient, database_session: Session,
) -> None:
    now = datetime.now(timezone.utc)
    for i in range(62):
        kind = "cleanup" if i >= 12 else ("verify_backup" if i % 2 else "backup")
        database_session.add(PlatformDataJob(
            id=f"job-{i:03d}", kind=kind, created_at=now, status="completed", operator_username="sample",
        ))
    database_session.commit()
    previous = client.get(PATH).json()
    assert set(previous) == {"items"} and len(previous["items"]) == 50
    assert all(row["kind"] == "cleanup" for row in previous["items"])
    first = client.get(PATH + "?category=backup&limit=8&offset=0").json()
    second = client.get(PATH + "?category=backup&limit=8&offset=8").json()
    assert first["total"] == second["total"] == 12
    assert [row["id"] for row in first["items"] + second["items"]] == [f"job-{i:03d}" for i in reversed(range(12))]
    assert client.get(PATH + "?category=cleanup&limit=8&offset=48").json()["total"] == 50
    assert client.get(PATH + "?category=backup&offset=12").json() == {"total": 12, "items": []}
    assert client.get(PATH + "?limit=1").json()["total"] == 62
    for query in ("?category=unknown", "?offset=-1", "?limit=101", "?limit=0"):
        assert client.get(PATH + query).status_code == 422


def test_manual_cleanup_requires_confirmed_preview(client: TestClient, database_session: Session) -> None:
    result = client.post(PATH, json=MANUAL)
    assert result.status_code == 409 and "重新统计" in result.json()["detail"]
    assert database_session.scalar(select(func.count()).select_from(PlatformDataJob)) == 0


def test_empty_or_modified_cleanup_preview_is_rejected(client: TestClient, database_session: Session) -> None:
    empty = client.get(PATH + "/preview").json()
    assert client.post(PATH, json={**MANUAL, "preview": empty}).status_code == 409
    asset = _asset(database_session)
    _snapshot(database_session, asset, 800)
    _snapshot(database_session, asset, 700)
    database_session.commit()
    confirmed = client.get(PATH + "/preview").json()
    assert confirmed["total"] == 1
    for changes in (
        {"cutoff_at": datetime.now(timezone.utc).isoformat()}, {"retention_days": confirmed["retention_days"] - 1},
        {"total": 99}, {"counts": []}, {"confirmation_token": "a" * 64},
    ):
        assert client.post(PATH, json={**MANUAL, "preview": {**confirmed, **changes}}).status_code in (409, 422)
    with patch.object(platform_data, "policy", return_value={"retention_days": confirmed["retention_days"] + 1}):
        assert client.post(PATH, json={**MANUAL, "preview": confirmed}).status_code == 409
    original = platform_data_cleanup.preview

    def swapped(*args: object, **kwargs: object) -> dict[str, object]:
        return {**original(*args, **kwargs), "counts": [{"resource": "different", "label": "其他", "count": 1}]}

    with patch.object(platform_data_cleanup, "preview", side_effect=swapped):
        assert client.post(PATH, json={**MANUAL, "preview": confirmed}).status_code == 409
    _snapshot(database_session, asset, 850)
    database_session.commit()
    assert client.post(PATH, json={**MANUAL, "preview": confirmed}).status_code == 409
    assert database_session.scalar(select(func.count()).select_from(PlatformDataJob)) == 0


def test_cleanup_preview_expires_and_keeps_exact_cutoff(client: TestClient, database_session: Session) -> None:
    asset = _asset(database_session)
    _snapshot(database_session, asset, 800)
    _snapshot(database_session, asset, 700)
    database_session.commit()
    preview = client.get(PATH + "/preview").json()
    foreign = platform_data.preview(database_session, client.app.state.runtime_settings, "another", "another-id")
    assert client.post(PATH, json={**MANUAL, "preview": foreign}).status_code == 409
    with patch.object(platform_data, "_now", return_value=datetime.now(timezone.utc) + timedelta(minutes=6)):
        assert client.post(PATH, json={**MANUAL, "preview": preview}).status_code == 409
    response = client.post(PATH, json={**MANUAL, "preview": preview})
    assert response.status_code == 202
    job = database_session.get(PlatformDataJob, response.json()["id"])
    assert job is not None
    assert datetime.fromisoformat(job.parameters["cutoff_at"]) == datetime.fromisoformat(preview["cutoff_at"])
    assert "confirmation_token" not in job.parameters
