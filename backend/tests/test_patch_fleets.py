from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
from secrets import token_urlsafe
from typing import Iterator
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from src.models.asset import Asset, AssetEnvironment, OsFamily
from src.models.auth import AuthSession
from src.models.cmdb import CmdbChangeAudit
from src.models.credential import Credential
from src.models.platform_setting import PlatformSetting
from src.models.vulnerability import VulnerabilityCase, VulnerabilityFinding
from src.services import auth, patch_execution, patch_transaction, rpm_patch
from test_patch_update import _seed_patch_target

URL = "/api/v1/patches/fleets"
HOSTS = ["patch-asset", "east", "west"]
GROUPS = [["patch-finding"], ["east-1", "east-2"], ["west-1"]]
ITEM = dict[str, object]


@dataclass
class Lab:
    client: TestClient
    db: Session
    uid: str = field(default_factory=lambda: str(uuid4()))
    writes: list[str] = field(default_factory=list)
    reads: list[str] = field(default_factory=list)
    versions: dict[tuple[str, str], str] = field(default_factory=dict)
    fail: str = ""
    stop: str = ""
    revoke: str = ""

    def create(self, groups: list[list[str]] = GROUPS, size: int = 2, code: int = 201) -> ITEM:
        response = self.client.post(URL, json={"id": self.uid, "groups": groups, "size": size})
        assert response.status_code == code, response.text
        return response.json()

    def get(self) -> ITEM:
        response = self.client.get(f"{URL}/{self.uid}")
        assert response.status_code == 200
        assert "plan_id" not in response.text and "receipt" not in response.text and "SHA256:" not in response.text
        return response.json()

    def command(self, action: str, *, code: int = 202, **data: object) -> ITEM:
        body = {"action": action, "version": self.get()["version"]}
        if action == "execute":
            body.update(reason="例行维护", confirmation="确认本批回退" if self.get()["rollback"] else "确认本批更新")
        response = self.client.post(f"{URL}/{self.uid}/commands", json={**body, **data})
        assert response.status_code == code, response.text
        return self.get()

    def preview(
        self, client: MagicMock, findings: list[VulnerabilityFinding], rollback: bool, deadline: float, *, apt: bool,
    ) -> list[rpm_patch.PackageChange]:
        self.reads.append(client.host)
        if client.host == self.stop:
            raise rpm_patch.PatchUpdateError("预检失败")
        return [
            rpm_patch.PackageChange(
                item.package_name, self.versions.get((client.host, item.package_name), item.installed_version),
                item.installed_version if rollback else rpm_patch.normalize(item.fixed_version), "x86_64", "dnf",
            ) for item in findings
        ]

    def dispatch(self, client: MagicMock, changes: list[rpm_patch.PackageChange], rollback: bool, deadline: float) -> int:
        self.writes.append(client.host)
        if client.host == self.fail:
            raise TimeoutError
        self.versions.update({(client.host, item.name): item.after for item in changes})
        return 0


def _seed(db: Session) -> None:
    _seed_patch_target(db)
    for n, host in enumerate(HOSTS[1:], 1):
        db.add(Asset(id=host, name=host, host=f"192.0.2.{10+n}", ssh_port=22, os_family=OsFamily.OPENEULER,
                     environment=AssetEnvironment.TEST, credential_id="patch-credential"))
        db.add(VulnerabilityCase(id=host, asset_id=host, asset_name=host, cve_id="CVE-2026-0001",
                                 status="open", audit_history=[]))
        for index, uid in enumerate(GROUPS[n]):
            db.add(VulnerabilityFinding(
                id=uid, case_id=host, scan_task_id="patch-scan", scan_task_name="test",
                asset_id=host, asset_name=host, knowledge_version="kb",
                cve_id="CVE-2026-0001", advisory_id="ADV-1", title="Test", severity="high",
                package_name=("openssl", "libssl")[index], installed_version="0:3.0.1-1.oe2403",
                fixed_version="3.0.1-2.oe2403", source_name="Vendor", conclusion="confirmed",
                confidence="high", evidence_chain=[],
            ))
    db.commit()


@pytest.fixture
def lab(client: TestClient, database_session: Session, monkeypatch: pytest.MonkeyPatch) -> Lab:
    db = database_session
    _seed(db)
    credential = db.get(Credential, "patch-credential")
    assert credential
    credential.encrypted_secret, credential.nonce = client.app.state.credential_vault.encrypt(
        token_urlsafe(), credential.id, credential.credential_type.value,
    )
    secret = token_urlsafe(24) + "1Aa!"
    auth.create_user(db, "fleet-user", secret, "admin")
    client.headers.pop("Authorization")
    assert client.post("/api/v1/auth/login", json={"username": "fleet-user", "password": secret}).status_code == 200
    target = Lab(client, db)

    @contextmanager
    def connect(asset: Asset, _: Credential, __: str) -> Iterator[MagicMock]:
        connection = MagicMock()
        connection.host = asset.id
        connection.get_transport.return_value.get_remote_server_key.return_value.fingerprint = "SHA256:" + asset.id
        yield connection
        if asset.id == target.revoke:
            db.execute(update(AuthSession).values(revoked_at=datetime.now(timezone.utc)))
            db.commit()

    monkeypatch.setattr(patch_execution, "open_client", connect)
    monkeypatch.setattr(patch_transaction, "preview", target.preview)
    monkeypatch.setattr(patch_transaction, "dispatch", target.dispatch)
    monkeypatch.setattr(patch_transaction, "read_version", lambda c, row, end: (target.versions[c.host, row.name], row.arch))
    return target


def test_waves_single_and_multi_package_round_trip(lab: Lab) -> None:
    assert lab.create()["state"] == "pending"
    assert not lab.reads
    lab.create(code=409)
    assert lab.client.get(URL).json()["total"] == 1
    first = lab.command("preview")
    assert first["state"] == "ready" and lab.reads == HOSTS[:2] and not lab.writes
    lab.command("execute", confirmation="确认本批回退", code=400)
    assert lab.command("execute")["state"] == "pending"
    lab.command("execute", version=first["version"], code=409)
    assert lab.writes == HOSTS[:2]
    assert lab.command("preview")["state"] == "ready"
    assert lab.command("execute")["state"] == "complete"
    rows = lab.client.get("/api/v1/patches").json()
    assert not any(row.get("batch_rollback_id") or row.get("rollback_id") for row in rows)
    assert lab.command("rollback")["state"] == "ready"
    assert lab.command("execute")["state"] == "pending"
    assert lab.command("preview")["state"] == "ready"
    assert lab.command("execute")["state"] == "rolled_back"
    assert lab.writes == HOSTS + HOSTS[::-1]
    assert all(value == "0:3.0.1-1.oe2403" for value in lab.versions.values())
    lab.command("rollback", code=409)
    lab.db.expire_all()
    assert all(row.status == "open" for row in lab.db.scalars(select(VulnerabilityCase)))
    assert lab.db.scalar(select(CmdbChangeAudit.id).where(CmdbChangeAudit.entity_id == lab.uid))


@pytest.mark.parametrize("groups", [
    [GROUPS[0], ["east-1"]], [GROUPS[0], GROUPS[0]], [GROUPS[0], ["missing"]],
    [["east-1"], ["east-2"]], [GROUPS[0], ["east-1", "west-1"]],
])
def test_reject_invalid_targets_before_connect(lab: Lab, groups: list[list[str]]) -> None:
    lab.create(groups=groups, code=409)
    assert not lab.reads


def test_failed_preflight_stops_before_writing_allows_rollback_of_prior_wave(lab: Lab) -> None:
    lab.create(size=1)
    lab.command("preview")
    lab.command("execute")
    lab.stop = "east"
    assert lab.command("preview")["state"] == "blocked"
    lab.command("execute", code=409)
    assert lab.writes == HOSTS[:1]
    assert lab.command("rollback")["state"] == "ready"
    assert lab.command("execute")["state"] == "rolled_back"
    assert lab.writes == [HOSTS[0]] * 2


def test_unverified_transaction_does_not_move_on_or_replay(lab: Lab) -> None:
    lab.create(size=3)
    lab.command("preview")
    lab.fail = "east"
    result = lab.command("execute")
    assert result["state"] == "uncertain"
    assert [row["state"] for row in result["hosts"]] == ["applied", "uncertain", "pending"]
    for operation in ("preview", "execute", "rollback"):
        lab.command(operation, code=409)
    assert lab.writes == HOSTS[:2]


def test_expired_plan_rejected_before_any_dispatch(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.services import patch_fleets
    lab.create()
    lab.command("preview")
    monkeypatch.setattr(patch_fleets, "now", lambda: datetime.now(timezone.utc) + timedelta(hours=1))
    lab.command("execute", code=409)
    assert not lab.writes


def test_inflight_access_revoked_stops_next_host(lab: Lab) -> None:
    lab.create()
    plan = lab.command("preview")
    lab.revoke = HOSTS[0]
    response = lab.client.post(f"{URL}/{lab.uid}/commands", json={
        "action": "execute", "version": plan["version"], "reason": "维护窗口", "confirmation": "确认本批更新",
    })
    assert response.status_code == 202
    assert lab.writes == HOSTS[:1]
    lab.db.expire_all()
    setting = lab.db.get(PlatformSetting, "patch.fleet." + lab.uid)
    assert setting and json.loads(setting.value)["state"] == "blocked"
    assert lab.client.get(URL).status_code == 401


def test_emergency_identity_cannot_open_or_create(client: TestClient) -> None:
    assert client.get(URL).status_code == 403
    assert client.post(URL, json={"id": str(uuid4()), "groups": GROUPS, "size": 1}).status_code == 403


def test_fleet_receipt_cannot_be_taken_out_of_order_by_batch_route(lab: Lab) -> None:
    lab.create()
    lab.command("preview")
    lab.command("execute")
    case = lab.db.get(VulnerabilityCase, "east")
    assert case
    event = case.audit_history[-2]
    assert event["fleet_id"] == lab.uid
    response = lab.client.post("/api/v1/patches/batches/preflight", json={
        "finding_ids": GROUPS[1], "rollback_id": event["batch_id"],
    })
    assert response.status_code == 409
    assert lab.writes == HOSTS[:2]


def test_lost_worker_can_freeze_but_not_replay(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.services import patch_fleet_worker, patch_fleets
    lab.create()
    lab.command("preview")
    saved: list[tuple] = []
    work = patch_fleet_worker.work
    monkeypatch.setattr(patch_fleet_worker, "work", lambda *args: saved.append(args))
    assert lab.command("execute")["state"] == "running"
    lab.command("freeze", code=409, confirmation="冻结超时批次")
    monkeypatch.setattr(patch_fleets, "now", lambda: datetime.now(timezone.utc) + timedelta(minutes=16))
    assert lab.command("freeze", confirmation="冻结超时批次")["state"] == "uncertain"
    work(*saved[0])
    lab.command("execute", code=409)
    assert not lab.writes


@pytest.mark.parametrize("rollback", [True, False])
def test_rpm_single_package_requires_exact_summary(rollback: bool) -> None:
    action = "Downgrade" if rollback else "Upgrade"
    message = f"qa noarch 1.0-1 repo 1 k\nTransaction Summary\n====\n{action} 1 Package\n\nOperation aborted.\n"
    rows = [rpm_patch.PackageChange("qa", "0:0.9-1", "0:1.0-1", "noarch", "dnf")]
    assert patch_transaction._rpm_plan(message, rows, rollback)
    assert not patch_transaction._rpm_plan(message.replace("1 Package", "2 Packages"), rows, rollback)
    assert not patch_transaction._rpm_plan(message + "Install 1 Package", rows, rollback)
