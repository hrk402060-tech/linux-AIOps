from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal, require_admin
from src.models.asset import Asset, AssetEnvironment, AssetLifecycleStatus, AssetStatus, OsFamily
from src.models.auth import User
from src.models.cmdb import CmdbChangeAudit
from src.services.monitoring_writes import SampleTarget, prepare_sample
from test_automation_workflows import ROOT, create, execute, plan, step


@pytest.fixture
def targets(client: TestClient, database_session: Session) -> list[str]:
    user = User(username="reviewer", role="admin", password_hash="unused")
    ids = [str(uuid4()), str(uuid4())]
    database_session.add(user)
    for index, key in enumerate(ids):
        database_session.add(Asset(id=key, name=f"资产 {index}", host=f"192.0.2.{index + 1}", group_name=f"原组{index}",
                                   environment=AssetEnvironment.TEST, os_family=OsFamily.DEBIAN))
    database_session.commit()
    principal = AuthPrincipal(user.username, user.role, user.id, "session")
    client.app.dependency_overrides[require_admin] = lambda: principal
    return ids


def batch(ids: list[str]) -> dict:
    return {**step("group", kind="asset_group"), "asset_ids": ids, "group_name": "预发布"}


def apply(client: TestClient, item: dict, *, expected: int = 200, targets: list[dict] | None = None) -> dict:
    path = f"{ROOT}/{item['id']}"
    if targets is None:
        targets = client.get(f"{path}/targets").json()
    result = client.post(f"{path}/commands", json={
        "step_id": "group", "action": "apply", "version": item["version"], "targets": targets,
    })
    assert result.status_code == expected, result.text
    return result.json()


def groups(session: Session) -> list[str]:
    session.expire_all()
    return list(session.scalars(select(Asset.group_name).order_by(Asset.name)))


@pytest.mark.parametrize("success", [True, False])
def test_only_selected_branch_runs_and_cannot_replay(client: TestClient, success: bool) -> None:
    item = create(client, step("check"), step("ok", "check"),
                  dict(step("error", "check"), when="failure"), step("child", "ok"))
    started = execute(client, item, "start")
    item = execute(client, started, "confirm" if success else "reject", "check")
    assert item["run"]["states"] == {
        "check": "passed" if success else "failed", "ok": "ready" if success else "skipped",
        "error": "skipped" if success else "ready", "child": "blocked" if success else "skipped",
    }
    execute(client, item, "confirm", "check", 409)
    execute(client, item, "confirm", "error" if success else "ok", 409)
    item = execute(client, item, "confirm", "ok" if success else "error")
    if success:
        item = execute(client, item, "confirm", "child")
    assert item["run"]["status"] == ("completed" if success else "failed_final")
    assert execute(client, item, "start")["run"]["number"] == 2


@pytest.mark.parametrize("action", ["reject", "cancel", "confirm"])
def test_batch_is_reviewed_atomic_reversible_and_audited(
    client: TestClient, database_session: Session, targets: list[str], action: str,
) -> None:
    item = create(client, batch(targets), step("review", "group"))
    started = execute(client, item, "start")
    assert groups(database_session) == ["原组0", "原组1"]
    execute(client, started, "confirm", "group", 409)
    applied = apply(client, started)
    assert groups(database_session) == ["预发布", "预发布"]
    apply(client, started, expected=409)
    item = execute(client, applied, action, "review" if action != "cancel" else None)
    reverted = action != "confirm"
    assert groups(database_session) == (["原组0", "原组1"] if reverted else ["预发布", "预发布"])
    assert item["run"]["batch"]["status"] == ("rolled_back" if reverted else "applied")
    assert item["run"]["status"] == {"confirm": "completed", "reject": "rolled_back", "cancel": "cancelled"}[action]
    changes = list(database_session.scalars(select(CmdbChangeAudit).where(CmdbChangeAudit.entity_id.in_(targets))))
    assert len(changes) == (4 if reverted else 2)
    assert all(c.operator_username == "reviewer" and c.before_snapshot != c.after_snapshot for c in changes)
    next_run = execute(client, item, "start")
    assert next_run["run"]["batch"] is None
    assert client.get(f"{ROOT}/{item['id']}/runs/1").json() == item["run"]


def test_apply_never_overwrites_stale_or_missing_preview(
    client: TestClient, database_session: Session, targets: list[str],
) -> None:
    item = execute(client, create(client, batch(targets), step("end", "group")), "start")
    path = f"{ROOT}/{item['id']}/targets"
    preview = client.get(path)
    assert preview.headers["cache-control"] == "no-store" and len(preview.json()) == 2
    apply(client, item, expected=409, targets=preview.json()[:1])
    database_session.get(Asset, targets[1]).group_name = "他人调整"
    database_session.commit()
    apply(client, item, expected=409, targets=preview.json())
    assert groups(database_session) == ["原组0", "他人调整"]
    database_session.get(Asset, targets[0]).lifecycle_status = AssetLifecycleStatus.DISABLED
    database_session.commit()
    assert client.get(path).status_code == 409
    apply(client, item, expected=409, targets=preview.json())
    assert groups(database_session) == ["原组0", "他人调整"]


def test_rollback_never_overwrites_newer_revision_even_if_group_was_restored(
    client: TestClient, database_session: Session, targets: list[str],
) -> None:
    item = apply(client, execute(client, create(client, batch(targets), step("review", "group")), "start"))
    database_session.get(Asset, targets[0]).group_name = "临时改动"
    database_session.commit()
    database_session.get(Asset, targets[0]).group_name = "预发布"
    database_session.commit()
    failed = execute(client, item, "reject", "review")
    assert failed["run"]["status"] == "rollback_conflict"
    assert failed["run"]["batch"]["status"] == "conflict"
    assert groups(database_session) == ["预发布", "预发布"]
    assert client.get(f"{ROOT}/{item['id']}").json() == failed


def test_batch_rechecks_account_on_execution(client: TestClient, database_session: Session, targets: list[str]) -> None:
    item = execute(client, create(client, batch(targets), step("review", "group")), "start")
    preview = client.get(f"{ROOT}/{item['id']}/targets").json()
    database_session.scalar(select(User).where(User.username == "reviewer")).enabled = False
    database_session.commit()
    apply(client, item, expected=403, targets=preview)
    client.app.dependency_overrides.pop(require_admin)
    apply(client, item, expected=403, targets=preview)
    assert groups(database_session) == ["原组0", "原组1"]


def test_auto_failure_immediately_restores_batch_and_opens_failure_review(
    client: TestClient, database_session: Session, targets: list[str],
) -> None:
    item = execute(client, create(client, batch(targets), step("receipt", "group", kind="backup_receipt"),
                                 dict(step("fallback", "receipt"), when="failure")), "start")
    failed = apply(client, item)
    assert failed["run"]["states"]["fallback"] == "ready"
    assert failed["run"]["batch"]["status"] == "rolled_back"
    assert groups(database_session) == ["原组0", "原组1"]
    assert execute(client, failed, "confirm", "fallback")["run"]["status"] == "rolled_back"


def test_invalid_batch_and_branches_rejected(client: TestClient, targets: list[str]) -> None:
    for invalid in [batch([]), batch([targets[0]] * 2), dict(batch(targets), group_name=" "),
                    dict(step("x"), when="failure"), dict(step("x"), asset_ids=targets),
                    dict(batch(targets), when="failure", depends_on=["end"])]:
        assert client.post(ROOT, json=plan(invalid, step("end"))).status_code == 422
    assert client.post(ROOT, json=plan(batch(targets), dict(batch(targets), id="second"))).status_code == 422


def test_ordinary_monitoring_does_not_prevent_reverting_an_untouched_group(
    client: TestClient, database_session: Session, targets: list[str],
) -> None:
    item = apply(client, execute(client, create(client, batch(targets), step("review", "group")), "start"))
    target = database_session.get(Asset, targets[0])
    prior = target.updated_at
    prepare_sample(database_session, SampleTarget.capture(target, None),
                   datetime.now(timezone.utc), AssetStatus.ONLINE, None)
    database_session.commit()
    assert target.updated_at != prior
    result = execute(client, item, "cancel")
    assert result["run"]["batch"]["status"] == "rolled_back"
    assert groups(database_session) == ["原组0", "原组1"]
    assert target.status == AssetStatus.ONLINE


def test_revoked_cancel_cannot_change_batch_but_another_admin_can_finish(
    client: TestClient, database_session: Session, targets: list[str],
) -> None:
    item = apply(client, execute(client, create(client, batch(targets), step("review", "group")), "start"))
    database_session.scalar(select(User).where(User.username == "reviewer")).enabled = False
    other = User(username="relief", role="admin", password_hash="unused")
    database_session.add(other)
    database_session.commit()
    execute(client, item, "cancel", code=403)
    assert groups(database_session) == ["预发布", "预发布"]
    principal = AuthPrincipal(other.username, other.role, other.id, "session")
    client.app.dependency_overrides[require_admin] = lambda: principal
    stopped = execute(client, item, "cancel")
    assert stopped["run"]["batch"]["reverted_by"] == "relief"
    assert groups(database_session) == ["原组0", "原组1"]


def test_batch_snapshot_reads_and_duplicate_creation_require_current_admin(
    client: TestClient, database_session: Session, targets: list[str],
) -> None:
    definition = plan(batch(targets), step("review", "group"))
    created = client.post(ROOT, json=definition)
    assert created.status_code == 201
    item = apply(client, execute(client, created.json(), "start"))
    path = f"{ROOT}/{item['id']}"
    assert client.get(f"{path}/runs/1").json()["batch"]["before"][0]["id"] == targets[0]
    database_session.scalar(select(User).where(User.username == "reviewer")).enabled = False
    database_session.commit()
    for revoke_session in (False, True):
        if revoke_session:
            client.app.dependency_overrides.pop(require_admin)
        for response in (client.get(path), client.get(f"{path}/runs/1"), client.post(ROOT, json=definition)):
            assert response.status_code == 403
            assert targets[0] not in response.text


def test_an_independent_failure_skips_the_entire_change_chain(client: TestClient, targets: list[str]) -> None:
    item = create(client, batch(targets), step("dependent", "group"), step("check", kind="backup_receipt"))
    item = execute(client, item, "start")
    assert item["run"]["states"] == {"group": "skipped", "dependent": "skipped", "check": "failed"}
    assert item["run"]["status"] == "failed_final"
