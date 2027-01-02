from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import Session

from src.models.asset import Asset
from src.models.auth import AuthSession, User
from src.services import probe_http, probes
from src.services.auth import hash_token
from test_probes_api import create_payload, seed_target

URL = "/api/v1/probes"
ALLOW = "192.0.2.40/32"
FORM = {"interval_minutes": 5, "expected_version": 0}


def login(client: TestClient, db: Session) -> User:
    user = User(id=str(uuid4()), username="plan-owner", password_hash="unused",
                role="admin", enabled=True, must_change_password=False)
    token = uuid4().hex
    db.add_all([user, AuthSession(id=str(uuid4()), user_id=user.id, token_hash=hash_token(token),
                                 expires_at=datetime.now(timezone.utc) + timedelta(hours=1))])
    db.commit()
    client.headers.pop("Authorization")
    client.headers["Origin"] = "http://localhost:5173"
    client.cookies.set("sentinel_session", token)
    return user


@pytest.fixture
def target(client: TestClient, database_session: Session, monkeypatch: pytest.MonkeyPatch) -> str:
    client.app.state.runtime_settings.probe_allowed_cidrs = ALLOW
    monkeypatch.setattr(probe_http, "_platform_addresses", lambda: set())
    service, asset = seed_target(database_session)
    response = client.post(URL, json=create_payload(service, asset))
    assert response.status_code == 201
    return URL + "/" + response.json()["id"]


def test_require_real_admin_and_cas(client: TestClient, target: str, database_session: Session) -> None:
    path = target + "/schedule"
    assert client.put(path, json=FORM).status_code == 403
    user = login(client, database_session)
    for bad in [0, -1, 1441, 2.5, True, "1"]:
        assert client.put(path, json={**FORM, "interval_minutes": bad}).status_code == 422
    assert client.put(path, json=FORM).status_code == 200
    assert client.put(path, json=FORM).status_code == 409
    shown = client.get(URL).json()["items"][0]["schedule"]
    assert shown["interval_minutes"] == 5 and shown["version"] == 1 and shown["next_at"]
    assert user.id not in str(shown)
    assert client.put(path, json={"interval_minutes": None, "expected_version": 1}).status_code == 200
    user.role = "operator"
    database_session.commit()
    assert client.put(path, json={**FORM, "expected_version": 2}).status_code == 403


def test_no_duplicate_claim_or_catchup_after_restart(
    client: TestClient, target: str, database_session: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.services import probe_schedule
    login(client, database_session)
    assert client.put(target + "/schedule", json=FORM).status_code == 200
    send = Mock(return_value=dict(status="healthy", http_status=200, latency_ms=1, error_code=None))
    monkeypatch.setattr(probes, "check_http", send)
    factory = client.app.state.session_factory
    now = datetime.now(timezone.utc)
    probe_schedule.tick(factory, ALLOW, now)
    send.assert_not_called()
    after = now + timedelta(hours=2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: probe_schedule.tick(factory, ALLOW, after), range(2)))
    probe_schedule.tick(factory, ALLOW, after)
    send.assert_called_once()
    plan = client.get(URL).json()["items"][0]["schedule"]
    assert plan["last_status"] == "healthy" and plan["next_at"]
    history = client.get(target + "/runs").json()
    assert history["total"] == 1 and history["items"][0]["config_snapshot"]["trigger"] == "schedule"
    assert client.patch(target, json={"status": "disabled"}).status_code == 200
    assert client.patch(target, json={"status": "active"}).status_code == 200
    probe_schedule.tick(factory, ALLOW, after + timedelta(minutes=6))
    assert client.get(URL).json()["items"][0]["schedule"]["interval_minutes"] is None
    send.assert_called_once()


@pytest.mark.parametrize("revoke", ["account", "allowlist", "asset"])
def test_scheduler_rechecks_owner_and_target(
    client: TestClient, target: str, database_session: Session, monkeypatch: pytest.MonkeyPatch, revoke: str,
) -> None:
    from src.services import probe_schedule
    user = login(client, database_session)
    assert client.put(target + "/schedule", json=FORM).status_code == 200
    send = Mock(side_effect=AssertionError("revoked"))
    monkeypatch.setattr(probes, "check_http", send)
    if revoke == "account":
        user.role = "auditor"
    elif revoke == "allowlist":
        assert client.put(URL + "/policy", json={"allowed_cidrs": ""}).status_code == 200
    else:
        database_session.query(Asset).one().host = "192.0.2.41"
    database_session.commit()
    probe_schedule.tick(client.app.state.session_factory, ALLOW, datetime.now(timezone.utc) + timedelta(minutes=6))
    if revoke == "account":
        assert client.get(target + "/runs").status_code == 403
        assert client.get(URL).json()["total"] == 0
        client.headers["Authorization"] = "Bearer " + client.app.state.api_admin_token
    assert client.get(target + "/runs").json()["total"] == 0
    plan = client.get(URL).json()["items"][0]["schedule"]
    assert plan["last_status"] == "blocked" and plan["interval_minutes"] is None
    send.assert_not_called()


def test_temporary_dns_failure_is_recorded_and_retried_but_drift_stops(
    client: TestClient, database_session: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.services import probe_schedule
    monkeypatch.setattr(probe_http, "_platform_addresses", lambda: set())
    client.app.state.runtime_settings.probe_allowed_cidrs = ALLOW
    monkeypatch.setattr(probe_http, "_resolve", lambda host: {"192.0.2.40"})
    service, asset = seed_target(database_session)
    body = create_payload(service, asset, url="https://app.example.test/ready")
    target = URL + "/" + client.post(URL, json=body).json()["id"]
    login(client, database_session)
    assert client.put(target + "/schedule", json=FORM).status_code == 200
    answers = Mock(side_effect=[probe_http.DnsUnavailable("timeout"), {"192.0.2.40"}, {"192.0.2.41"}])
    monkeypatch.setattr(probe_http, "_resolve", answers)
    send = Mock(return_value=dict(status="healthy", http_status=200, latency_ms=1, error_code=None))
    monkeypatch.setattr(probes, "check_http", send)
    for step, status in enumerate(("error", "healthy", "blocked"), 1):
        now = datetime.now(timezone.utc) + timedelta(minutes=step * 6)
        probe_schedule.tick(client.app.state.session_factory, ALLOW, now)
        assert client.get(URL).json()["items"][0]["schedule"]["last_status"] == status
    runs = client.get(target + "/runs").json()["items"]
    assert sorted(row["error_code"] or "" for row in runs) == ["", "dns_unavailable"]
    send.assert_called_once()
