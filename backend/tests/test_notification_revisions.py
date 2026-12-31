from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.models.alert_notification import AlertNotificationAudit
from src.models.platform_setting import PlatformSetting
from src.services import alert_notification_config as smtp, notification_channels as webhook
from notification_versions import EMAIL, HOOK

CHANNELS = [("PATCH", EMAIL), ("PUT", HOOK)]


@pytest.mark.parametrize("method,path", CHANNELS)
def test_missing_blank_and_stale_versions_are_rejected(client: TestClient, method: str, path: str) -> None:
    original = client.get(path).json()
    assert original.get("revision") and original == client.get(path).json()
    body = {"enabled": False}
    for tag in (None, "", " ", "*", "stale", '"stale', '"stale","other"'):
        headers = {} if tag is None else {"If-Match": tag}
        refused = client.request(method, path, json=body, headers=headers)
        assert refused.status_code == 409 and "刷新" in refused.json()["detail"]
    assert client.get(path).json() == original
    headers = {"If-Match": f'"{original["revision"]}"'}
    first = client.request(method, path, json=body, headers=headers)
    assert first.status_code == 200
    assert first.json()["revision"] != original["revision"]
    assert client.request(method, path, json=body, headers=headers).status_code == 409
    assert client.get(path).json() == first.json()


@pytest.mark.parametrize("method,path,field", [("PATCH", EMAIL, "password"), ("PUT", HOOK, "token")])
def test_secret_only_changes_advance_revision_even_with_identical_clock(
    client: TestClient, method: str, path: str, field: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    instant = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(smtp, "utc_now", lambda: instant)
    old = client.get(path).json()["revision"]
    for change in ("placeholder-1", "placeholder-2"):
        response = client.request(method, path, json={"enabled": False, field: change}, headers={"If-Match": old})
        assert response.status_code == 200 and change not in response.text
        new = response.json()["revision"]
        assert new and new != old
        assert client.get(path).json()["revision"] == new
        assert client.request(method, path, json={"enabled": False}, headers={"If-Match": old}).status_code == 409
        old = new


@pytest.mark.parametrize("method,path", CHANNELS)
def test_one_creation_and_one_followup_per_revision(
    client: TestClient, database_session: Session, method: str, path: str,
) -> None:
    for _ in range(2):
        barrier = Barrier(2)

        def store() -> tuple[int, dict[str, object]]:
            revision = client.get(path).json()["revision"]
            barrier.wait(timeout=8)
            response = client.request(method, path, headers={"If-Match": revision}, json={"enabled": False})
            return response.status_code, response.json()

        with ThreadPoolExecutor(max_workers=2) as workers:
            requests = [workers.submit(store) for _ in range(2)]
            results = sorted((job.result(timeout=20) for job in requests), key=lambda result: result[0])
        assert [code for code, _ in results] == [200, 409]
        assert client.get(path).json() == results[0][1]
    if path == EMAIL:
        assert database_session.scalar(select(func.count()).select_from(AlertNotificationAudit)) == 2


def test_existing_webhook_record_has_a_stable_version_without_backfill(
    client: TestClient, database_session: Session,
) -> None:
    before = client.get(HOOK).json()["revision"]
    raw = '{"enabled":false,"updated_at":"2025-01-01T00:00:00+00:00"}'
    database_session.add(PlatformSetting(key=webhook.KEY, value=raw, updated_by="fixture"))
    database_session.commit()
    old = client.get(HOOK).json()["revision"]
    assert old != before and client.get(HOOK).json()["revision"] == old
    assert database_session.get(PlatformSetting, webhook.KEY).value == raw
    body = {"enabled": False}
    assert client.put(HOOK, headers={"If-Match": before}, json=body).status_code == 409
    saved = client.put(HOOK, headers={"If-Match": old}, json=body)
    assert saved.status_code == 200 and saved.json()["revision"] != old
