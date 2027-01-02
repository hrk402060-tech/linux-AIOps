from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, Mock

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal, require_admin
from src.models.vulnerability import VulnerabilityCase, VulnerabilityFinding
from src.services import patch_execution, rpm_patch
from test_patch_update import _seed_patch_target

PATH = "/api/v1/patches/batches/"
IDS = ["patch-finding", "other"]
UPDATE = {"finding_ids": IDS}


def _copy(session: Session, *, shared: bool, key: str = "other") -> VulnerabilityFinding:
    first = session.get(VulnerabilityFinding, IDS[0])
    assert first
    other = VulnerabilityFinding(**{
        **{column.name: getattr(first, column.name) for column in first.__table__.columns},
        "id": key, "package_name": "libssl",
    })
    if not shared:
        other.cve_id, other.case_id = "CVE-2027-0002", "second-case"
        session.add(VulnerabilityCase(
            id=other.case_id, asset_id=first.asset_id, asset_name=first.asset_name,
            cve_id=other.cve_id, status="open", audit_history=[],
        ))
    session.add(other)
    session.commit()
    return other


@pytest.fixture
def remote(client: TestClient, database_session: Session, monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    _seed_patch_target(database_session)
    client.app.dependency_overrides[require_admin] = lambda: AuthPrincipal("alice", "admin", None, "session")
    monkeypatch.setattr(client.app.state.credential_vault, "decrypt", Mock(return_value="test"))
    connection = MagicMock()
    ssh = connection.__enter__.return_value
    ssh.get_transport.return_value.get_remote_server_key.return_value.fingerprint = "SHA256:qa"
    monkeypatch.setattr(patch_execution, "open_client", Mock(return_value=connection))
    return ssh


def _confirm(client: TestClient, payload: dict[str, object]) -> dict[str, object]:
    response = client.post(PATH + "preflight", json=payload)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert {row["name"] for row in plan["packages"]} == {"openssl", "libssl"}
    return {**payload, "plan_id": plan["plan_id"], "reason": "维护窗口",
            "confirmation": "确认整批回退" if "rollback_id" in payload else "确认联合更新"}


def _prepare(ssh: MagicMock, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.services import patch_transaction as transaction

    ssh.versions = {name: "0:3.0.1-1.oe2403" for name in ["openssl", "libssl"]}
    ssh.manager = "dnf"
    ssh.arch = "x86_64"

    def preview(
        _client: object, findings: list[VulnerabilityFinding], rollback: bool, deadline: float, *, apt: bool,
    ) -> list[rpm_patch.PackageChange]:
        return [rpm_patch.PackageChange(
            row.package_name, ssh.versions[row.package_name],
            row.installed_version if rollback else rpm_patch.normalize(row.fixed_version), ssh.arch, ssh.manager,
        ) for row in findings]

    def dispatch(_client: object, changes: list[rpm_patch.PackageChange], rollback: bool, deadline: float) -> int:
        ssh.versions.update({item.name: item.after for item in changes})
        return 0

    ssh.dispatch.side_effect = dispatch
    monkeypatch.setattr(transaction, "preview", preview)
    monkeypatch.setattr(transaction, "dispatch", ssh.dispatch)
    monkeypatch.setattr(transaction, "read_version", lambda c, row, deadline: (ssh.versions[row.name], ssh.arch))


@pytest.mark.parametrize("shared", [False, True])
def test_full_receipt_only_once(
    client: TestClient, database_session: Session, remote: MagicMock, monkeypatch: pytest.MonkeyPatch, shared: bool,
) -> None:
    _copy(database_session, shared=shared)
    _prepare(remote, monkeypatch)
    rows = client.get("/api/v1/patches").json()
    assert sorted(key for row in rows for key in row["batch_finding_ids"]) == sorted(IDS)
    change = _confirm(client, UPDATE)
    assert not remote.dispatch.called
    assert client.post(PATH + "execute", json={**change, "confirmation": "确认更新软件包"}).status_code == 400
    assert client.post(PATH + "execute", json=change).status_code == 200
    assert client.post(PATH + "execute", json=change).status_code == 409
    assert remote.dispatch.call_count == 1
    rows = client.get("/api/v1/patches").json()
    receipt = rows[0]["batch_rollback_id"]
    assert all(row["batch_rollback_id"] == receipt and not row["rollback_enabled"] for row in rows)
    assert all(sorted(row["batch_rollback_ids"]) == sorted(IDS) for row in rows)
    assert client.post("/api/v1/patches/patch-finding/rollback", json={
        "reason": "单包回退", "confirmation": "确认回退软件包", "rollback_id": receipt,
    }).status_code == 409
    rollback = _confirm(client, {**UPDATE, "rollback_id": receipt})
    assert client.post(PATH + "execute", json={**rollback, "rollback_id": "a" * 32}).status_code == 409
    assert client.post(PATH + "execute", json=rollback).status_code == 200
    assert client.post(PATH + "execute", json=rollback).status_code == 409
    assert remote.dispatch.call_count == 2
    database_session.expire_all()
    for case in database_session.query(VulnerabilityCase):
        assert case.status == "open" and case.operator == "alice"
        assert case.audit_history[-2]["status"] == "patch_rolled_back"
        assert case.audit_history[-2]["rollback_of"] == receipt
    assert not any(row.get("batch_rollback_id") for row in client.get("/api/v1/patches").json())


@pytest.mark.parametrize("problem", ["operator", "token", "duplicate", "single", "mixed", "spoof", "low", "same", "missing"])
def test_invalid_selection_never_reaches_ssh(
    client: TestClient, database_session: Session, remote: MagicMock, problem: str,
) -> None:
    other = _copy(database_session, shared=False)
    payload = dict(UPDATE)
    if problem == "operator":
        client.app.dependency_overrides[require_admin] = lambda: AuthPrincipal("qa", "operator", None, "session")
    elif problem == "token":
        client.app.dependency_overrides.pop(require_admin)
    elif problem == "mixed":
        other.asset_id = "other-asset"
    elif problem == "same":
        other.package_name = "openssl"
    elif problem == "low":
        other.confidence = "low"
    elif problem == "missing":
        _copy(database_session, shared=True, key="third")
    elif problem == "spoof":
        payload["targets"] = ["arbitrary"]
    else:
        payload["finding_ids"] = [IDS[0]] * (2 if problem == "duplicate" else 1)
    database_session.commit()
    response = client.post(PATH + "preflight", json=payload)
    assert response.status_code in ({403} if problem in {"operator", "token"} else {409, 422})
    assert not remote.get_transport.called


@pytest.mark.parametrize("problem", ["peer", "arch", "version", "plan", "operator", "case", "finding", "rescan", "expiry"])
def test_changed_plan_is_blocked(
    client: TestClient, database_session: Session, remote: MagicMock, monkeypatch: pytest.MonkeyPatch, problem: str,
) -> None:
    other = _copy(database_session, shared=False)
    _prepare(remote, monkeypatch)
    change = _confirm(client, UPDATE)
    if problem == "peer":
        remote.get_transport.return_value.get_remote_server_key.return_value.fingerprint = "SHA256:different"
    elif problem == "arch":
        remote.arch = "i386"
    elif problem == "version":
        remote.versions["openssl"] = "0:0.9-1"
    elif problem == "plan":
        change["plan_id"] = "b" * 32
    elif problem == "operator":
        client.app.dependency_overrides[require_admin] = lambda: AuthPrincipal("bob", "admin", None, "session")
    elif problem == "case":
        case = database_session.get(VulnerabilityCase, other.case_id)
        assert case
        case.audit_history = [*case.audit_history, {"status": "open"}]
    elif problem == "finding":
        other.advisory_id = "ADV-2"
    elif problem == "rescan":
        new = _copy(database_session, shared=True, key="rescan")
        new.scan_task_id = "new-scan"
        new.detected_at = datetime.now(timezone.utc) + timedelta(minutes=1)
    else:
        from src.services import patch_batches
        monkeypatch.setattr(patch_batches, "_now", lambda: datetime.now(timezone.utc) + timedelta(hours=1))
    database_session.commit()
    assert client.post(PATH + "execute", json=change).status_code == 409
    assert not remote.dispatch.called


@pytest.mark.parametrize("problem", ["partial", "timeout", "read", "nonzero"])
def test_every_member_is_checked_after_an_uncertain_dispatch(
    client: TestClient, database_session: Session, remote: MagicMock, monkeypatch: pytest.MonkeyPatch, problem: str,
) -> None:
    from src.services import patch_transaction as transaction

    _copy(database_session, shared=False)
    _prepare(remote, monkeypatch)
    change = _confirm(client, UPDATE)
    remote.dispatch.side_effect = TimeoutError() if problem == "timeout" else None
    remote.dispatch.return_value = 1 if problem == "nonzero" else 0
    desired = ("0:3.0.1-2.oe2403", "x86_64")
    actual = {"partial": ("0:3.0.1-1.oe2403", "x86_64"), "read": TimeoutError()}.get(problem, desired)
    read = Mock(side_effect=[actual, desired])
    monkeypatch.setattr(transaction, "read_version", read)
    response = client.post(PATH + "execute", json=change)
    assert response.status_code == 409 and "复扫" in response.json()["detail"]
    assert read.call_count == 2
    assert client.post(PATH + "execute", json=change).status_code == 409
    assert remote.dispatch.call_count == 1
    rows = client.get("/api/v1/patches").json()
    assert all(row["change_status"] == "patch_uncertain" and not row.get("batch_rollback_id") for row in rows)
    assert all(row["status"] == "pending_verification" and not row["execution_enabled"] for row in rows)
    database_session.expire_all()
    assert all(case.audit_history[-2]["status"] == "patch_uncertain" for case in database_session.query(VulnerabilityCase))
    assert all("回读" in case.audit_history[-2]["reason"] or "尚未核实" in case.audit_history[-2]["reason"]
               for case in database_session.query(VulnerabilityCase))


@pytest.mark.parametrize("problem", ["partial", "member", "receipt", "host", "version", "manager", "drift"])
def test_rollback_needs_all_original_verified_members(
    client: TestClient, database_session: Session, remote: MagicMock, monkeypatch: pytest.MonkeyPatch, problem: str,
) -> None:
    other = _copy(database_session, shared=False)
    _prepare(remote, monkeypatch)
    assert client.post(PATH + "execute", json=_confirm(client, UPDATE)).status_code == 200
    receipt = client.get("/api/v1/patches").json()[0]["batch_rollback_id"]
    payload = {**UPDATE, "rollback_id": receipt}
    database_session.expire_all()
    case = database_session.get(VulnerabilityCase, other.case_id)
    assert case
    if problem == "partial":
        rollback = _confirm(client, payload)
        remote.dispatch.side_effect = TimeoutError()
        assert client.post(PATH + "execute", json=rollback).status_code == 409
        rows = client.get("/api/v1/patches").json()
        assert all(row["change_status"] == "patch_rollback_uncertain" and not row.get("batch_rollback_id") for row in rows)
    elif problem == "member":
        case.audit_history = [*case.audit_history, {"status": "pending_verification"}]
    elif problem == "receipt":
        case.audit_history = [*case.audit_history[:-2], {**case.audit_history[-2], "batch_members": "[]"}, case.audit_history[-1]]
    elif problem == "host":
        remote.get_transport.return_value.get_remote_server_key.return_value.fingerprint = "SHA256:alternate"
    elif problem == "version":
        remote.versions["openssl"] = "0:0.9-1"
    elif problem == "manager":
        remote.manager = "yum"
    else:
        other.fixed_version = "3.0.1-3.oe2403"
    database_session.commit()
    if problem in {"member", "receipt", "drift"}:
        assert not any(item.get("batch_rollback_id") for item in client.get("/api/v1/patches").json())
    assert client.post(PATH + "preflight", json=payload).status_code == 409
    assert remote.dispatch.call_count == (2 if problem == "partial" else 1)


def test_lost_worker_has_a_durable_barrier_before_dispatch(
    client: TestClient, database_session: Session, remote: MagicMock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _copy(database_session, shared=False)
    _prepare(remote, monkeypatch)
    change = _confirm(client, UPDATE)
    remote.dispatch.side_effect = RuntimeError("synthetic worker failure")
    with pytest.raises(RuntimeError, match="synthetic worker failure"):
        client.post(PATH + "execute", json=change)
    assert client.post(PATH + "execute", json=change).status_code == 409
    assert remote.dispatch.call_count == 1
    database_session.expire_all()
    assert all(case.status == "pending_verification" and case.audit_history[-2]["phase"] == "reserved"
               for case in database_session.query(VulnerabilityCase))
