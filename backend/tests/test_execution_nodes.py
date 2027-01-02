import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal, require_admin
from src.models.auth import User
from src.models.cmdb import CmdbChangeAudit
from src.models.platform_setting import PlatformSetting

ROOT = "/api/v1/execution"
SAMPLE = {"memory_percent": 40.0, "disk_percent": 51.5, "load_1m": 0.15}


@pytest.fixture
def admin(client: TestClient, database_session: Session) -> TestClient:
    user = User(username="worker-manager", role="admin", password_hash="unused")
    database_session.add(user)
    database_session.commit()
    actor = AuthPrincipal(user.username, user.role, user.id, "session")
    client.app.dependency_overrides[require_admin] = lambda: actor
    return client


def register(client: TestClient, name: str, pool: str = "ops") -> dict:
    response = client.post(ROOT + "/nodes", json={"name": name, "pool": pool})
    assert response.status_code == 201, response.text
    return response.json()


def rpc(client: TestClient, node: dict, verb: str = "poll", **data: object):
    return client.post(
        f"{ROOT}/agent/{verb}", json=data,
        headers={"Authorization": "Bearer " + node["token"]},
    )


def submit(client: TestClient, **options: object) -> dict:
    body = {"id": str(uuid4()), "kind": "host", "pool": "ops", **options}
    response = client.post(ROOT + "/jobs", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_agent_isolation_and_admin_only(client: TestClient, admin: TestClient, database_session: Session) -> None:
    node = register(admin, "east")
    assert rpc(admin, node).json() is None
    status = admin.get(ROOT)
    assert status.json()["nodes"][0]["online"]
    assert "no-store" in status.headers["cache-control"]
    assert node["token"] not in status.text
    assert not any(node["token"] in row.value for row in database_session.scalars(select(PlatformSetting)))
    client.app.dependency_overrides.clear()
    assert client.get(ROOT).status_code == 403
    assert client.get(ROOT, headers={"Authorization": "Bearer " + node["token"]}).status_code == 401
    assert client.post(ROOT + "/agent/poll", json={}).status_code == 401


def test_concurrent_claim_only_one_can_finish(admin: TestClient, database_session: Session) -> None:
    nodes = [register(admin, "east"), register(admin, "west")]
    job = submit(admin)
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda node: rpc(admin, node).json(), nodes))
    assert replies.count(None) == 1
    other = replies.index(None)
    active = 1 - other
    lease = replies[active]
    assert lease["id"] == job["id"] and lease["kind"] == "host"
    auth = {"id": job["id"], "lease": lease["lease"]}
    assert rpc(admin, nodes[active]).json() is None
    assert rpc(admin, nodes[other], "complete", **auth, result=SAMPLE).status_code == 409
    assert rpc(admin, nodes[active], "renew", **auth).status_code == 200
    assert rpc(admin, nodes[active], "complete", **auth, result=SAMPLE).status_code == 200
    assert rpc(admin, nodes[active], "complete", **auth, result=SAMPLE).status_code == 409
    data = admin.get(ROOT).json()
    assert data["jobs"][0]["result"] == SAMPLE
    assert data["jobs"][0]["state"] == "succeeded"
    assert lease["lease"] not in json.dumps(data)
    assert {row.action for row in database_session.scalars(select(CmdbChangeAudit))} >= {"dispatch", "claim", "succeeded"}


def test_expiry_takeover_and_stale_reply(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(timezone.utc)
    monkeypatch.setattr("src.services.execution_nodes.now", lambda: now)
    a, b = register(admin, "west"), register(admin, "east")
    job = submit(admin)
    first = rpc(admin, a).json()
    now += timedelta(seconds=65)
    second = rpc(admin, b).json()
    assert second["id"] == job["id"] and first["lease"] != second["lease"]
    assert rpc(admin, a, "complete", id=job["id"], lease=first["lease"], result=SAMPLE).status_code == 409
    assert rpc(admin, b, "complete", id=job["id"], lease=second["lease"], result=SAMPLE).status_code == 200
    assert admin.get(ROOT).json()["jobs"][0]["attempt"] == 2


def test_targeting_rotation_cancellation_and_revocation(admin: TestClient) -> None:
    a, b, c = register(admin, "a"), register(admin, "b"), register(admin, "c", "other")
    job = submit(admin, node_id=a["id"])
    assert rpc(admin, b).json() is None and rpc(admin, c).json() is None
    reply = rpc(admin, a).json()
    assert admin.post(f"{ROOT}/jobs/{job['id']}/cancel").status_code == 200
    assert rpc(admin, a, "renew", id=job["id"], lease=reply["lease"]).status_code == 409
    rotated = admin.post(f"{ROOT}/nodes/{a['id']}/rotate").json()
    assert rpc(admin, a).status_code == 401
    second = submit(admin)
    assert rpc(admin, rotated).json()["id"] == second["id"]
    assert admin.post(f"{ROOT}/nodes/{a['id']}/disable").status_code == 200
    assert rpc(admin, rotated).status_code == 401
    assert rpc(admin, b).json()["id"] == second["id"]


def test_agent_cannot_inject_paths_or_payloads(admin: TestClient) -> None:
    node = register(admin, "checked")
    for fields in [{"kind": "command"}, {"alias": "../var/a"}, {"path": "/srv/secret"}, {"kind": "service"}]:
        invalid = {"id": str(uuid4()), "kind": "archive", "pool": "ops", **fields}
        assert admin.post(ROOT + "/jobs", json=invalid).status_code == 422
    job = submit(admin, kind="archive", alias="daily")
    assert rpc(admin, node).json() is None
    lease = rpc(admin, node, archives=["daily"]).json()
    assert rpc(admin, node, "complete", id=job["id"], lease=lease["lease"], result=SAMPLE).status_code == 422
    assert rpc(admin, node, "complete", id=job["id"], lease=lease["lease"],
               result={"verified": True, "bytes": 1234}).status_code == 200


def test_lease_exhaustion_and_duplicate_job_id(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = datetime.now(timezone.utc)
    monkeypatch.setattr("src.services.execution_nodes.now", lambda: clock)
    agent = register(admin, "lab")
    job = submit(admin)
    for _ in range(3):
        assert rpc(admin, agent).json()["id"] == job["id"]
        clock += timedelta(seconds=61)
    assert rpc(admin, agent).json() is None
    assert admin.get(ROOT).json()["jobs"][0]["error"] == "lease_exhausted"
    assert admin.post(ROOT + "/jobs", json={"id": job["id"], "kind": "host", "pool": "ops"}).status_code == 409


def test_withdrawn_manager_stops_renewal(admin: TestClient, database_session: Session) -> None:
    agent = register(admin, "node")
    submit(admin)
    lease = rpc(admin, agent).json()
    user = database_session.scalar(select(User).where(User.username == "worker-manager"))
    assert user
    user.enabled = False
    database_session.commit()
    proof = {"id": lease["id"], "lease": lease["lease"]}
    assert rpc(admin, agent, "renew", **proof).status_code == 409
    assert rpc(admin, agent, "complete", **proof, result=SAMPLE).status_code == 409
    user.enabled = True
    database_session.commit()
    assert admin.get(ROOT).json()["jobs"][0]["error"] == "permission_revoked"


def test_no_false_success_for_mismatching_files_or_stopped_service(admin: TestClient) -> None:
    agent = register(admin, "worker")
    for kind, error, result in [
        ("archive", "digest_mismatch", {"verified": False, "bytes": 55}),
        ("service", "not_active", {"state": "inactive"}),
    ]:
        job = submit(admin, kind=kind, alias="service1")
        reply = rpc(admin, agent, archives=["service1"], services=["service1"]).json()
        proof = {"id": job["id"], "lease": reply["lease"]}
        assert rpc(admin, agent, "complete", **proof, result={**result, "log": "not permitted"}).status_code == 422
        assert rpc(admin, agent, "complete", **proof, result=result).json()["state"] == "failed"
        assert admin.get(ROOT).json()["jobs"][0]["error"] == error
