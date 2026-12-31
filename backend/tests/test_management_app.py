"""Exercise the isolated management runtime without importing the original app."""
import base64
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
from uuid import uuid4

import fastapi
from fastapi.testclient import TestClient
import pytest

from src.config import Settings
from src.management_app import create_app
from src.models.platform_data import PlatformDataJob
from src.services import platform_data_backup


API = "/api/v1"
AUTH = f"{API}/auth"
JOBS = f"{API}/system/data-jobs"
POLICY = f"{AUTH}/access-policy"
CMDB = f"{API}/cmdb"


def password() -> str:
    return secrets.token_urlsafe(16) + "Q2!"


def settings(path: Path) -> Settings:
    return Settings(
        _env_file=None, database_url=f"sqlite:///{path / 'local.sqlite'}",
        auto_create_schema=True, auth_bootstrap_username="owner",
        auth_bootstrap_password=password(), auth_cookie_secure=False,
        credential_master_key=base64.b64encode(os.urandom(32)).decode("ascii"),
    )


def sign_in(client: TestClient, username: str, temp: str) -> str:
    response = client.post(f"{AUTH}/login", json={"username": username, "password": temp})
    assert response.status_code == 200 and response.json()["must_change_password"]
    assert client.get(f"{API}/system/status").status_code == 403
    new = password()
    changed = client.post(f"{AUTH}/change-password", json={"current_password": temp, "new_password": new})
    assert changed.status_code == 200 and not changed.json()["must_change_password"]
    return new


@pytest.fixture
def owner(tmp_path: Path) -> Iterator[TestClient]:
    config = settings(tmp_path)
    with TestClient(create_app(config)) as client:
        sign_in(client, "owner", config.auth_bootstrap_password.get_secret_value())
        yield client


def test_initial_login_and_restart(tmp_path: Path) -> None:
    config = settings(tmp_path)
    temporary = config.auth_bootstrap_password.get_secret_value()
    with TestClient(create_app(config)) as client:
        assert client.get("/api/health").json() == {"status": "ok"}
        assert client.get(f"{AUTH}/users").status_code == 401
        assert client.post(f"{AUTH}/login", json={"username": "owner", "password": temporary},
                           headers={"Origin": "https://different.invalid"}).status_code == 403
        new = sign_in(client, "owner", temporary)
        assert client.get(f"{AUTH}/me").headers["cache-control"] == "no-store"
        assert client.get(f"{API}/system/status").json()["database"] == "ok"
        assert client.post(f"{AUTH}/logout").status_code == 204
        assert client.get(f"{AUTH}/me").status_code == 401
    with TestClient(create_app(config)) as restarted:
        for secret, code in [(temporary, 401), (new, 200)]:
            response = restarted.post(f"{AUTH}/login", json={"username": "owner", "password": secret})
            assert response.status_code == code
        audit = restarted.get(f"{API}/audit-log?source=login&login_success=false").json()
        assert audit["total"] == 1 and audit["items"][0]["operator"] == "owner"
        assert temporary not in str(audit) and new not in str(audit)


def test_revocation_and_user_management(owner: TestClient) -> None:
    me = owner.get(f"{AUTH}/me").json()
    assert owner.patch(f"{AUTH}/users/{me['id']}", json={"enabled": False}).status_code == 409
    temporary = password()
    user = owner.post(f"{AUTH}/users", json={"username": "staff", "password": temporary}).json()
    path = f"{AUTH}/users/{user['id']}"
    staff = TestClient(owner.app)
    sign_in(staff, "staff", temporary)
    assert staff.get(f"{AUTH}/users").status_code == 403
    assert staff.get(f"{CMDB}/tree").status_code == 403
    assert staff.get(JOBS).status_code == 403
    session = owner.get(f"{AUTH}/sessions/page?user_id={user['id']}").json()["items"][0]
    assert not session["is_current"]
    assert owner.post(f"{path}/sessions/{session['id']}/revoke").status_code == 204
    assert staff.get(f"{AUTH}/me").status_code == 401
    reset = password()
    assert owner.post(f"{path}/reset-password", json={"password": reset}).status_code == 200
    sign_in(staff, "staff", reset)
    assert owner.patch(path, json={"enabled": False}).status_code == 200
    assert staff.get(f"{AUTH}/me").status_code == 401
    assert owner.post(f"{path}/unlock").status_code == 200
    assert owner.post(f"{path}/revoke-sessions").status_code == 204
    audit = owner.get(f"{API}/audit-log?source=user_access&page_size=2").json()
    assert audit["total"] >= 6 and len(audit["items"]) == 2
    assert reset not in str(audit) and temporary not in str(audit)


def test_permissions_take_effect_in_active_sessions(owner: TestClient) -> None:
    temp = password()
    user = owner.post(f"{AUTH}/users", json={"username": "reader", "password": temp, "role": "auditor"}).json()
    reader = TestClient(owner.app)
    sign_in(reader, "reader", temp)
    first = owner.get(POLICY).json()
    assert {item["page"] for item in first["catalog"]} == {"cmdb", "system", "audit-log"}
    entry = {"user_id": user["id"], "permissions": ["cmdb:write"], "role_ids": [], "group_ids": []}
    document = {"roles": [], "groups": [], "users": [entry]}
    assert owner.put(POLICY, json=document).status_code == 428
    headers = {"If-Match": first["revision"]}
    current = owner.put(POLICY, json=document, headers=headers).json()
    assert reader.get(f"{CMDB}/tree").status_code == 200
    assert reader.get(f"{AUTH}/me").json()["permissions"] == ["cmdb:read"]
    assert reader.post(f"{CMDB}/businesses", json={"name": "部门", "code": "A"}).status_code == 403
    entry["permissions"] = []
    assert owner.put(POLICY, json=document, headers=headers).status_code == 409
    headers["If-Match"] = current["revision"]
    assert owner.put(POLICY, json=document, headers=headers).status_code == 200
    assert reader.get(f"{CMDB}/tree").status_code == 403
    entry["permissions"] = ["assets:read"]
    headers["If-Match"] = owner.get(POLICY).json()["revision"]
    assert owner.put(POLICY, json=document, headers=headers).status_code == 422


def test_settings_revision_and_password_rules(owner: TestClient) -> None:
    path = f"{API}/system/settings"
    prefs = owner.get(path).json()
    basic = {**prefs["basic"], "platform_name": "业务服务中心", "display_density": "compact"}
    headers = {"If-Match": prefs["revisions"]["basic"]}
    assert owner.put(f"{path}/basic", json=basic).status_code == 428
    assert owner.put(f"{path}/basic", json=basic, headers=headers).json()["basic"] == basic
    assert owner.put(f"{path}/basic", json=basic, headers=headers).status_code == 409
    assert owner.get(path).json()["basic"] == basic
    auth = f"{API}/system/auth-policy"
    policy = owner.get(auth).json()
    data = {k: v for k, v in policy.items() if k not in {"updated_at", "updated_by", "source"}}
    data["password_min_length"] = 64
    assert owner.put(auth, json=data).status_code == 200
    short = password()
    response = owner.post(f"{AUTH}/users", json={"username": "test", "password": short})
    assert response.status_code == 422 and short not in response.text
    bad = owner.post(f"{AUTH}/users", json={"username": "test", "password": short[:5]})
    assert bad.status_code == 422 and short[:5] not in bad.text


def test_preferences_for_signed_in_users_only(owner: TestClient) -> None:
    path, admin_path = f"{API}/system/preferences", f"{API}/system/settings"
    staff = TestClient(owner.app)
    assert staff.get(path).status_code == 401
    temp = password()
    account = {"username": "local-reader", "password": temp}
    assert owner.post(f"{AUTH}/users", json=account).status_code == 201
    assert staff.post(f"{AUTH}/login", json=account).json()["must_change_password"]
    assert staff.get(path).status_code == 403
    reset = {"current_password": temp, "new_password": password()}
    assert staff.post(f"{AUTH}/change-password", json=reset).json()["permissions"] == []
    settings = owner.get(admin_path).json()
    assert staff.get(path).json() == settings["basic"]
    assert staff.get(admin_path).status_code == 403
    updated = {"platform_name": "业务管理入口", "timezone": "UTC", "display_density": "compact"}
    version = {"If-Match": settings["revisions"]["basic"]}
    assert owner.put(f"{admin_path}/basic", json=updated, headers=version).status_code == 200
    assert owner.get(path).json() == updated
    assert staff.get(path).json() == updated
    assert staff.put(path, json=updated).status_code == 405
    assert staff.post(f"{AUTH}/logout").status_code == 204
    assert staff.get(path).status_code == 401


def test_catalog_hierarchy_and_audit(owner: TestClient) -> None:
    assert owner.get(f"{CMDB}/discovery/preview").status_code == 404
    key = ""
    data: dict[str, str] = {}
    for collection, parent in [("businesses", "business_id"), ("applications", "application_id"),
                               ("services", "service_id"), ("apis", "api_id")]:
        payload = {**data, "code": "ORDERS", "name": f"订单 {collection}"}
        created = owner.post(f"{CMDB}/{collection}", json=payload)
        assert created.status_code == 201
        assert owner.post(f"{CMDB}/{collection}", json=payload).status_code == 409
        data = {parent: created.json()["id"]}
        if collection == "businesses":
            key = data[parent]
    tree = owner.get(f"{CMDB}/tree?lifecycle=all&query=apis").json()["businesses"]
    api = tree[0]["applications"][0]["services"][0]["apis"][0]
    assert api["business_id"] == key and api["id"] == data["api_id"]
    change = {"lifecycle_status": "archived", "lifecycle_reason": "停用"}
    assert owner.patch(f"{CMDB}/businesses/{key}", json=change).status_code == 200
    assert owner.get(f"{CMDB}/tree?lifecycle=active").json() == {"businesses": []}
    assert owner.patch(f"{CMDB}/apis/{api['id']}", json={"name": "禁止"}).status_code == 409
    assert owner.get(f"{API}/audit-log?source=cmdb&action=create").json()["total"] == 4
    assert owner.get(f"{CMDB}/businesses?lifecycle=archived").json()[0]["id"] == key
    assert owner.get(f"{CMDB}/apis/{api['id']}").json()["business_id"] == key


def test_backup_recovery_of_interrupted_run(tmp_path: Path) -> None:
    config = settings(tmp_path)
    with TestClient(create_app(config)) as client:
        new = sign_in(client, "owner", config.auth_bootstrap_password.get_secret_value())
        user_id = client.get(f"{AUTH}/me").json()["id"]
        with client.app.state.session_factory() as db:
            db.add(PlatformDataJob(id=str(uuid4()), kind="backup", status="running",
                                   operator_user_id=user_id, operator_username="owner",
                                   active_key="management", parameters={}, result={}))
            db.commit()
        assert client.post(JOBS, json={"kind": "backup", "confirmation": "yes"}).status_code == 409
    with TestClient(create_app(config)) as restarted:
        assert restarted.post(f"{AUTH}/login", json={"username": "owner", "password": new}).status_code == 200
        history = restarted.get(JOBS).json()
        assert history["total"] == 1 and history["items"][0]["error_code"] == "backup_interrupted"
        assert restarted.get(f"{API}/audit-log?action=failed").json()["total"] == 1


def test_replica_start_preserves_active_backup_until_lease_expires(tmp_path: Path) -> None:
    config = settings(tmp_path)
    with TestClient(create_app(config)) as first:
        new = sign_in(first, "owner", config.auth_bootstrap_password.get_secret_value())
        identifier = str(uuid4())
        with first.app.state.session_factory() as db:
            db.add(PlatformDataJob(id=identifier, kind="backup", status="running", operator_username="owner",
                                   active_key="management", parameters={}, result={}, lease_token=str(uuid4()),
                                   lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=10)))
            db.commit()
        with TestClient(create_app(config)) as peer:
            assert peer.post(f"{AUTH}/login", json={"username": "owner", "password": new}).status_code == 200
            assert peer.get(JOBS).json()["items"][0]["status"] == "running"
            assert peer.post(JOBS, json={"kind": "backup", "confirmation": "yes"}).status_code == 409
        with first.app.state.session_factory() as db:
            db.get(PlatformDataJob, identifier).lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
            db.commit()
        with TestClient(create_app(config)):
            result = first.get(JOBS).json()["items"][0]
            assert result["status"] == "failed" and result["error_code"] == "backup_interrupted"
        with first.app.state.session_factory() as db:
            job = db.get(PlatformDataJob, identifier)
            assert job.active_key is job.lease_expires_at is job.lease_token is None


@pytest.mark.skipif(os.name != "posix", reason="The production backup store requires Linux no-follow semantics")
def test_backup_and_isolated_verification(owner: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_data_backup, "STORAGE_ROOT", tmp_path)
    assert owner.post(JOBS, json={"kind": "cleanup", "confirmation": "delete"}).status_code == 422
    response = owner.post(JOBS, json={"kind": "backup", "confirmation": "yes"})
    assert response.status_code == 202
    job = owner.get(JOBS).json()["items"][0]
    assert job["status"] == "completed" and job["result"]["verified"]
    artifact = tmp_path / "backups" / job["result"]["filename"]
    assert artifact.stat().st_mode & 0o077 == 0 and b"owner" not in artifact.read_bytes()
    verify = {"kind": "verify_backup", "confirmation": "yes", "backup_job_id": job["id"]}
    assert owner.post(JOBS, json=verify).status_code == 202
    result = owner.get(JOBS).json()["items"][0]["result"]
    assert result["verification_target"] == "isolated_sqlite" and not result["native_engine_restore_verified"]
    artifact.write_bytes(b"damaged")
    assert owner.post(JOBS, json=verify).status_code == 202
    history = owner.get(f"{JOBS}?category=backup&limit=1").json()
    assert history["total"] == 3 and history["items"][0]["status"] == "failed"
    assert history["items"][0]["error_code"] == "backup_integrity_failed"


def test_distribution_is_self_contained(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    files = (root / "management-files.txt").read_text(encoding="utf-8").splitlines()
    assert len(files) == len(set(files))
    for name in files:
        assert ".." not in name and not Path(name).is_absolute() and name.endswith(".py")
        assert not any(part in name for part in ("main.py", "scan", "terminal", "probe", "diagnostic", "knowledge"))
        dest = tmp_path / "src" / name
        dest.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(root / "src" / name, dest)
    script = """
import sys
sys.path[:0] = ['.', sys.argv[1]]
from src.management_app import app
assert 'src.main' not in sys.modules
paths = {route.path for route in app.routes if hasattr(route, 'path')}
assert '/api/health' in paths
assert all(p == '/api/health' or p.startswith(('/api/v1/auth/', '/api/v1/cmdb/',
           '/api/v1/system/', '/api/v1/audit-log')) for p in paths)
from fastapi.testclient import TestClient
from src.config import Settings
from src.management_app import create_app
import secrets, base64
config = Settings(_env_file=None, database_url='sqlite:///tmp.sqlite', auto_create_schema=True,
                  auth_bootstrap_username='owner', auth_bootstrap_password=secrets.token_hex(16)+'Q2!',
                  credential_master_key=base64.b64encode(secrets.token_bytes(32)).decode())
with TestClient(create_app(config)) as client:
    assert client.get('/api/health').status_code == 200
    assert client.get('/api/v1/auth/me').status_code == 401
"""
    sdk = str(Path(fastapi.__file__).resolve().parents[1])
    subprocess.run([sys.executable, "-I", "-B", "-c", script, sdk], cwd=tmp_path, check=True, timeout=60)
