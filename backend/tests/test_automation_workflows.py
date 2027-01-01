from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal, require_admin
from src.models.cmdb import CmdbChangeAudit
from src.models.platform_data import PlatformDataJob
from src.models.platform_setting import PlatformSetting

ROOT = "/api/v1/automation-workflows"


def step(identifier: str, *parents: str, kind: str = "manual") -> dict:
    return {"id": identifier, "label": f"任务 {identifier}", "kind": kind, "depends_on": list(parents)}


def plan(*steps: dict) -> dict:
    return {"id": str(uuid4()), "name": "上线核验", "steps": list(steps) or [
        step("end", "a", "b"), step("a", "check"), step("b", "check"), step("check", kind="health"),
    ]}


def create(client: TestClient, *steps: dict) -> dict:
    response = client.post(ROOT, json=plan(*steps))
    assert response.status_code == 201, response.text
    return response.json()


def execute(client: TestClient, item: dict, action: str, target: str | None = None, code: int = 200) -> dict:
    result = client.post(f"{ROOT}/{item['id']}/commands", json={
        "version": item["version"], "action": action, "step_id": target,
    })
    assert result.status_code == code, result.text
    return result.json()


@pytest.mark.parametrize("steps", [
    [step("a")], [step("a"), step("a")], [step("a"), step("b", "missing")],
    [step("a"), step("b", "b")], [step("a", "b"), step("b", "a")],
    [step("a"), step("b", "a", "a")], [step("a"), step("b", kind="script")],
    [step("a"), dict(step("b"), command="unsupported")],
    [step("a"), dict(step("b"), label="  ")], [step(str(n)) for n in range(13)],
])
def test_reject_invalid_graph(client: TestClient, steps: list[dict]) -> None:
    assert client.post(ROOT, json=plan(*steps)).status_code == 422
    assert client.get(ROOT).json()["total"] == 0


def test_admin_only(client: TestClient) -> None:
    item = create(client)
    client.headers.pop("Authorization")
    assert client.get(ROOT).status_code == 401
    client.app.dependency_overrides[require_admin] = lambda: AuthPrincipal("ops", "operator", "1", "session")
    assert client.get(ROOT).status_code == 403
    assert client.get(f"{ROOT}/{item['id']}").status_code == 403
    assert client.post(ROOT, json=plan()).status_code == 403
    execute(client, item, "start", code=403)


def test_idempotency_concurrent_start_and_audit(client: TestClient, database_session: Session) -> None:
    body = plan()
    first = client.post(ROOT, json=body)
    assert first.status_code == 201
    assert client.post(ROOT, json=body).json() == first.json()
    assert client.post(ROOT, json={**body, "name": "改名"}).status_code == 409
    listing = client.get(ROOT)
    assert listing.json()["total"] == 1 and listing.headers["cache-control"] == "no-store"
    path = f"{ROOT}/{body['id']}/commands"
    with ThreadPoolExecutor(2) as pool:
        results = pool.map(lambda _: client.post(path, json={"version": 1, "action": "start"}), range(2))
        assert sorted(r.status_code for r in results) == [200, 409]
    assert database_session.scalar(select(func.count()).select_from(CmdbChangeAudit).where(
        CmdbChangeAudit.entity_id == body["id"],
    )) == 2


def test_join_rejection_recovery_and_run_history(client: TestClient) -> None:
    item = execute(client, create(client), "start")
    assert item["run"]["states"] == {"check": "passed", "a": "ready", "b": "ready", "end": "blocked"}
    execute(client, item, "start", code=409)
    execute(client, item, "confirm", "end", 409)
    execute(client, item, "confirm", "check", 409)
    reviewed = execute(client, item, "confirm", "a")
    execute(client, item, "confirm", "b", 409)
    assert reviewed["run"]["states"]["end"] == "blocked"
    refused = execute(client, reviewed, "reject", "b")
    assert refused["run"]["status"] == "failed"
    execute(client, refused, "confirm", "end", 409)
    execute(client, refused, "retry", "b", 409)
    repaired = execute(client, refused, "confirm", "b")
    assert repaired["run"]["states"]["end"] == "ready"
    finished = execute(client, repaired, "confirm", "end")
    assert finished["run"]["status"] == "completed"
    assert [event["step_id"] for event in finished["run"]["events"]] == ["check", "a", "b", "b", "end"]
    assert all(event["actor"] and event["at"] for event in finished["run"]["events"])
    next_run = execute(client, finished, "start")
    assert next_run["run"]["number"] == 2
    path = f"{ROOT}/{item['id']}"
    assert client.get(path).json() == next_run
    assert client.get(f"{path}/runs/1").json() == finished["run"]
    assert client.get(f"{path}/runs/3").status_code == 404
    stopped = execute(client, next_run, "cancel")
    assert stopped["run"]["status"] == "cancelled"
    execute(client, stopped, "confirm", "b", 409)


def test_backup_receipt_must_match_latest_backup(client: TestClient, database_session: Session) -> None:
    item = create(client, step("source", kind="backup_receipt"), step("accept", "source"))
    item = execute(client, item, "start")
    assert item["run"]["status"] == "failed"
    now = datetime.now(timezone.utc)
    backup_id = str(uuid4())
    database_session.add_all([
        PlatformDataJob(id=backup_id, kind="backup", status="completed", operator_username="system", finished_at=now),
        PlatformDataJob(id=str(uuid4()), kind="verify_backup", status="completed", operator_username="system",
                        parameters={"backup_job_id": str(uuid4())}, finished_at=now),
    ])
    database_session.commit()
    item = execute(client, item, "retry", "source")
    assert item["run"]["states"]["accept"] == "blocked"
    database_session.add(PlatformDataJob(id=str(uuid4()), kind="verify_backup", status="completed",
                                        operator_username="system", parameters={"backup_job_id": backup_id},
                                        finished_at=datetime.now(timezone.utc)))
    database_session.commit()
    item = execute(client, item, "retry", "source")
    assert item["run"]["states"]["accept"] == "ready"
    assert database_session.scalar(select(func.count()).select_from(PlatformDataJob)) == 3


def test_bad_storage_never_overwritten(client: TestClient, database_session: Session) -> None:
    item = create(client)
    row = database_session.get(PlatformSetting, f"automation.plan.{item['id']}")
    row.value = '{"unexpected":true}'
    database_session.commit()
    execute(client, item, "start", code=503)
    database_session.refresh(row)
    assert row.value == '{"unexpected":true}'
