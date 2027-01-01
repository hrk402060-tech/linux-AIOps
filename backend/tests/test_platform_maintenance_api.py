"""Recovery request API: synthetic application users and disposable mount directories."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import sys

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from src.models.auth import User
from src.models.cmdb import CmdbChangeAudit
from src.services import auth, platform_maintenance as service

URL = "/api/v1/platform-maintenance/recovery"
REVISION, POINT, CANDIDATE, PREVIOUS = (letter * 32 for letter in "abcd")
LINUX = pytest.mark.skipif(sys.platform != "linux", reason="Linux maintenance mounts")


def point() -> dict:
    return {"id": POINT, "created_at": "2026-01-01T00:00:00Z", "tables": 84, "rows": 0}


def view(**overrides: object) -> dict:
    return {"revision": REVISION, "phase": "ready", "points": [point()],
            "candidate": None, "previous": None, **overrides}


def request(action: str = "backup", target: str | None = None) -> dict:
    return {"revision": REVISION, "action": action, "target": target, "confirmation": target or "backup"}


@pytest.fixture
def admin(client: TestClient, database_session: Session) -> TestClient:
    client.headers.pop("Authorization")
    pwd = secrets.token_hex(20) + "As3!"
    auth.create_user(database_session, "ops-admin", pwd, "admin")
    assert client.post("/api/v1/auth/login", json={"username": "ops-admin", "password": pwd}).status_code == 200
    return client


@pytest.fixture
def inbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "maintenance"
    (root / "view").mkdir(parents=True)
    (root / "inbox").mkdir(mode=0o700)
    monkeypatch.setattr(service, "ROOT", root)
    (root / "view/status.json").write_text(json.dumps(view()))
    return root / "inbox/request.json"


def test_hidden_unconfigured_or_unauthorized(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "ROOT", tmp_path / "absent")
    assert client.get(URL).status_code == 404
    assert client.post(URL, json=request()).status_code == 403
    client.headers.clear()
    for r in (client.get(URL), client.post(URL, json=request())):
        assert r.status_code == 401 and "no-store" in r.headers["Cache-Control"]


def test_confirmation_and_fields_never_echo_input(admin: TestClient, inbox: Path) -> None:
    for invalid in ({"confirmation": "private"}, {"actor": "private"}, {"target": "private"},
                    {"revision": "private"}, {"action": "private"}):
        result = admin.post(URL, json={**request(), **invalid})
        assert result.status_code == 422 and "private" not in result.text
    assert not inbox.exists()


def test_request_rechecks_roles_and_blocks_cross_origin(admin: TestClient, inbox: Path, database_session: Session) -> None:
    assert admin.post(URL, json=request(), headers={"Origin": "https://other.invalid"}).status_code == 403
    user = database_session.scalar(select(User).where(User.username == "ops-admin"))
    assert user
    user.role = "auditor"
    database_session.commit()
    assert admin.post(URL, json=request()).status_code == 403
    assert admin.get(URL).status_code == 403
    assert not inbox.exists()


@LINUX
@pytest.mark.parametrize(("phase", "action", "target", "candidate", "previous"), [
    ("ready", "backup", None, None, None), ("ready", "restore", POINT, None, None),
    ("prepared", "switch", CANDIDATE, CANDIDATE, None),
    ("switched", "revert", PREVIOUS, None, PREVIOUS),
    ("switched", "backup", None, None, PREVIOUS),
])
def test_submit_once_and_redact(
    admin: TestClient, database_session: Session, inbox: Path, phase: str,
    action: str, target: str | None, candidate: str | None, previous: str | None,
) -> None:
    state = view(phase=phase, candidate=candidate, previous=previous)
    (inbox.parents[1] / "view/status.json").write_text(json.dumps(state))
    first = admin.get(URL)
    assert first.json() == {**state, "requested": None}
    assert first.headers["Cache-Control"] == "no-store"
    result = admin.post(URL, json=request(action, target))
    assert result.status_code == 202 and result.headers["Cache-Control"] == "no-store"
    assert result.json() == {**state, "requested": {"action": action, "target": target}}
    assert admin.get(URL).json() == result.json()
    assert "ops-admin" not in result.text
    data = json.loads(inbox.read_bytes())
    assert data.pop("requested_at") and not inbox.stat().st_mode & 0o077
    assert data == {"revision": REVISION, "action": action, "target": target, "actor": "ops-admin"}
    before = inbox.read_bytes()
    assert admin.post(URL, json=request(action, target)).status_code == 409
    assert inbox.read_bytes() == before
    audit = database_session.scalars(select(CmdbChangeAudit).where(
        CmdbChangeAudit.entity_type == "platform_maintenance")).one()
    assert audit.operator_username == "ops-admin" and audit.after_snapshot["action"] == action
    assert "confirmation" not in audit.after_snapshot


@LINUX
def test_wrong_phase_target_or_revision(admin: TestClient, inbox: Path) -> None:
    for data in [request("switch", CANDIDATE), request("revert", PREVIOUS), request("restore", PREVIOUS),
                 {**request(), "revision": "e" * 32}]:
        assert admin.post(URL, json=data).status_code == 409
    for phase in ("detached", "failed"):
        (inbox.parents[1] / "view/status.json").write_text(json.dumps(view(phase=phase)))
        assert admin.post(URL, json=request()).status_code == 409
    assert not inbox.exists()


@LINUX
def test_expired_pending_request_cannot_be_overwritten(admin: TestClient, inbox: Path) -> None:
    assert admin.post(URL, json=request()).status_code == 202
    old = datetime.now(timezone.utc) - timedelta(minutes=31)
    data = {**json.loads(inbox.read_bytes()), "requested_at": old.isoformat()}
    inbox.write_text(json.dumps(data))
    assert admin.get(URL).status_code == 409
    assert admin.post(URL, json=request()).status_code == 409
    assert json.loads(inbox.read_bytes()) == data


@LINUX
def test_malicious_mount_data_is_not_exposed(admin: TestClient, inbox: Path) -> None:
    path = inbox.parents[1] / "view/status.json"
    for text in ["private" * 50000, json.dumps(view(points=[point(), point()])),
                 json.dumps(view(path="/private")), '{"phase":"private","phase":"ready"}',
                 json.dumps(view(points=[{**point(), "rows": True}]))]:
        path.write_text(text)
        r = admin.get(URL)
        assert r.status_code == 503 and "private" not in r.text and str(path) not in r.text
        assert admin.post(URL, json=request()).status_code == 503
    assert not inbox.exists()


@LINUX
def test_no_symlink_or_hardlinked_files(admin: TestClient, inbox: Path) -> None:
    path = inbox.parents[1] / "view/status.json"
    elsewhere = path.with_name("elsewhere")
    path.rename(elsewhere)
    path.symlink_to(elsewhere)
    assert admin.get(URL).status_code == 503
    path.unlink()
    os.link(elsewhere, path)
    assert admin.get(URL).status_code == 503
    path.unlink()
    elsewhere.rename(path)
    inbox.symlink_to(path)
    assert admin.post(URL, json=request()).status_code == 503
    assert json.loads(path.read_bytes()) == view()


@LINUX
def test_parallel_submission_is_exclusive(admin: TestClient, inbox: Path) -> None:
    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(lambda _: admin.post(URL, json=request()).status_code, range(2)))
    assert sorted(codes) == [202, 409] and inbox.is_file()


@LINUX
def test_audit_failure_does_not_leave_actionable_request(
    admin: TestClient, inbox: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reject(session: Session) -> None:
        if any(isinstance(row, CmdbChangeAudit) for row in session.new):
            raise OperationalError("not-for-output", {}, RuntimeError("private"))
        commit(session)
    commit = Session.commit
    monkeypatch.setattr(Session, "commit", reject)
    result = admin.post(URL, json=request())
    assert result.status_code == 503 and "private" not in result.text
    assert not list(inbox.parent.iterdir())
