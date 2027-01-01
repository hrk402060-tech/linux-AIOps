from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal, require_admin
from src.models.asset import Asset, AssetEnvironment, OsFamily
from src.models.credential import Credential, CredentialType
from src.models.ssh_host_key import SshHostKey
from src.models.vulnerability import VulnerabilityCase, VulnerabilityFinding
from src.services import patch_execution, patch_history, rpm_patch

_RPM_PREVIEW = (
    1, "openssl x86_64 3.0.1-2.oe2403 repo 123 k\nTransaction Summary\n====\nUpgrade 1 Package\n\nOperation aborted.\n",
)


def test_rpm_update_is_limited_to_the_confirmed_name_epoch_version_and_arch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[str] = []
    outputs = iter([
        (0, "openssl\t0:3.0.1-1.oe2403\tx86_64\n"),
        (0, "dnf\n"), (0, "openssl\t0:3.0.1-2.oe2403\tx86_64\n"),
        (0, "-1\n"), _RPM_PREVIEW, (0, ""),
        (0, "openssl\t0:3.0.1-2.oe2403\tx86_64\n"),
    ])

    def run(_client: object, command: str, _deadline: float) -> tuple[int, str]:
        commands.append(command)
        return next(outputs)

    monkeypatch.setattr(rpm_patch, "_run", run)
    rpm_patch.update_package(Mock(), "openssl", "0:3.0.1-1.oe2403", "3.0.1-2.oe2403")
    assert "--assumeno" in commands[4]
    assert "openssl-0:3.0.1-2.oe2403.x86_64" in commands[5]
    assert "--setopt=gpgcheck=1" in commands[5]
    assert "obsoletes=0" in commands[5]
    assert "upgrade" in commands[5]
    assert "downgrade" not in commands[5]


@pytest.mark.parametrize("installed, comparison", [
    ("0:3.0.1-3.oe2403", "-1"),
    ("0:3.0.1-1.oe2403", "1"),
])
def test_stale_scan_or_lower_target_never_dispatches_update(
    monkeypatch: pytest.MonkeyPatch, installed: str, comparison: str,
) -> None:
    run = Mock(side_effect=[
        (0, f"openssl\t{installed}\tx86_64\n"), (0, "dnf\n"),
        (0, "openssl\t0:3.0.1-2.oe2403\tx86_64\n"), (0, comparison),
    ])
    monkeypatch.setattr(rpm_patch, "_run", run)
    with pytest.raises(rpm_patch.PatchUpdateError) as error:
        rpm_patch.update_package(Mock(), "openssl", "0:3.0.1-1.oe2403", "3.0.1-2.oe2403")
    assert not error.value.verify_required
    assert all(" upgrade " not in call.args[1] for call in run.call_args_list)


def test_rejects_rpm_specs_that_can_select_multiple_or_different_packages() -> None:
    assert rpm_patch.is_rpm_advice(SimpleNamespace(
        conclusion="confirmed", confidence="high", knowledge_version="kb",
        package_name="openssl", installed_version="0:3.0-1.oe2403", fixed_version="3.0-2.oe2403",
    ))
    for name in ("*", "--allowerasing", "pkg; reboot", "/tmp/something.rpm"):
        assert not rpm_patch.valid_package_name(name)


def test_connection_loss_after_dispatch_requires_verification(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rpm_patch, "_run", Mock(side_effect=[
        (0, "openssl\t0:3.0.1-1.oe2403\tx86_64\n"),
        (0, "dnf\n"), (0, "openssl\t0:3.0.1-2.oe2403\tx86_64\n"),
        (0, "-1\n"), _RPM_PREVIEW, TimeoutError(),
    ]))
    with pytest.raises(rpm_patch.PatchUpdateError) as error:
        rpm_patch.update_package(Mock(), "openssl", "0:3.0.1-1.oe2403", "3.0.1-2.oe2403")
    assert error.value.verify_required


@pytest.mark.parametrize(("outcome", "expected_code", "case_status"), [
    ("applied", 200, "pending_verification"),
    ("blocked", 409, "open"),
    ("uncertain", 409, "pending_verification"),
])
def test_execute_checks_role_confirmation_and_audits_result(
    client: TestClient, database_session: Session, monkeypatch: pytest.MonkeyPatch,
    outcome: str, expected_code: int, case_status: str,
) -> None:
    role = "operator"

    def principal() -> AuthPrincipal:
        return AuthPrincipal("actual-admin", role, None, "session")

    _seed_patch_target(database_session)
    apply = Mock(return_value=(outcome, "执行测试结果"))
    monkeypatch.setattr(patch_execution, "_apply", apply)
    endpoint = "/api/v1/patches/patch-finding/execute"
    payload = {"reason": "批准本次更新", "confirmation": "确认更新软件包", "operator": "forged"}
    assert client.post(endpoint, json=payload).status_code == 403  # emergency token is read-only here
    client.app.dependency_overrides[require_admin] = principal
    assert client.post(endpoint, json=payload).status_code == 403
    role = "admin"
    assert client.post(endpoint, json={**payload, "confirmation": "错误确认文本"}).status_code == 400
    assert not apply.called
    assert client.get("/api/v1/patches").json()[0]["execution_enabled"] is True
    assert client.post(endpoint, json=payload).status_code == expected_code
    database_session.expire_all()
    case = database_session.get(VulnerabilityCase, "patch-case")
    assert case is not None and case.status == case_status
    assert case.audit_history[0]["status"] == f"patch_{outcome}"
    assert case.audit_history[0]["operator"] == "actual-admin"
    if case_status != "open":
        assert client.post(endpoint, json=payload).status_code == 409
        assert apply.call_count == 1


def _seed_patch_target(session: Session) -> None:
    session.add(Credential(
        id="patch-credential", name="test", username="root",
        credential_type=CredentialType.PASSWORD, encrypted_secret=b"test", nonce=b"test", key_version="test-v1",
    ))
    session.add(Asset(
        id="patch-asset", name="patch-target", host="192.0.2.4", ssh_port=22,
        os_family=OsFamily.OPENEULER, environment=AssetEnvironment.TEST, credential_id="patch-credential",
    ))
    session.add(SshHostKey(
        id="patch-key", asset_id="patch-asset", host="192.0.2.4", port=22,
        key_type="ssh-ed25519", fingerprint="SHA256:test", public_key="test", confirmed_by="test",
    ))
    session.add(VulnerabilityCase(
        id="patch-case", asset_id="patch-asset", asset_name="patch-target",
        cve_id="CVE-2026-0001", status="open", audit_history=[],
    ))
    session.add(VulnerabilityFinding(
        id="patch-finding", case_id="patch-case", scan_task_id="patch-scan", scan_task_name="test",
        asset_id="patch-asset", asset_name="patch-target", knowledge_version="kb",
        cve_id="CVE-2026-0001", advisory_id="ADV-1", title="Test", severity="high",
        package_name="openssl", installed_version="0:3.0.1-1.oe2403", fixed_version="3.0.1-2.oe2403",
        source_name="Vendor", conclusion="confirmed", confidence="high", evidence_chain=[],
    ))
    session.commit()


@pytest.mark.parametrize("system", [OsFamily.DEBIAN, OsFamily.UBUNTU, OsFamily.OPENEULER])
def test_rollback_requires_a_verified_update_and_distinct_current_receipt(
    client: TestClient, database_session: Session, monkeypatch: pytest.MonkeyPatch, system: OsFamily,
) -> None:
    from src.services import apt_patch

    _seed_patch_target(database_session)
    asset = database_session.get(Asset, "patch-asset")
    finding = database_session.get(VulnerabilityFinding, "patch-finding")
    assert asset and finding
    asset.os_family = system
    rpm = system == OsFamily.OPENEULER
    if not rpm:
        finding.installed_version, finding.fixed_version = "1:3.0-1~deb12u1", "1:3.0-1~deb12u2"
    database_session.commit()
    manager = "dnf" if rpm else "apt"
    arch = "x86_64" if rpm else "amd64"
    before, after = finding.installed_version, ("0:" if rpm else "") + finding.fixed_version
    verified = rpm_patch.PackageChange("openssl", before, after, arch, manager)
    module = rpm_patch if rpm else apt_patch
    update = Mock(return_value=verified)
    restore = Mock(return_value=rpm_patch.PackageChange("openssl", after, before, arch, manager))
    monkeypatch.setattr(module, "update_package", update)
    monkeypatch.setattr(module, "rollback_package", restore)
    monkeypatch.setattr(client.app.state.credential_vault, "decrypt", Mock(return_value="test"))
    connection = MagicMock()
    peer = connection.__enter__.return_value.get_transport.return_value.get_remote_server_key.return_value
    peer.fingerprint = "SHA256:synthetic"
    monkeypatch.setattr(patch_execution, "open_client", Mock(return_value=connection))
    principal = AuthPrincipal("admin-test", "admin", None, "session")
    client.app.dependency_overrides[require_admin] = lambda: principal
    path = "/api/v1/patches/patch-finding/"
    payload = {"reason": "维护窗口", "confirmation": "确认更新软件包"}
    assert client.get("/api/v1/patches").json()[0]["execution_enabled"] is True
    assert client.post(path + "execute", json=payload).status_code == 200
    item = client.get("/api/v1/patches").json()[0]
    assert item["rollback_enabled"] and item["package_manager"] == manager
    assert item["verified_version"] == after and item["package_arch"] == arch
    _check_rollback_guards(client, path, item["rollback_id"], restore)
    rollback = {"reason": "业务异常", "confirmation": "确认回退软件包", "rollback_id": item["rollback_id"]}
    peer.fingerprint = "SHA256:changed"
    assert client.post(path + "rollback", json=rollback).status_code == 409
    restore.assert_not_called()
    peer.fingerprint = "SHA256:synthetic"
    assert client.post(path + "rollback", json=rollback).status_code == 200
    assert client.post(path + "rollback", json=rollback).status_code == 409
    assert restore.call_count == 1 and restore.call_args.args[1] == verified
    _check_restored(client, database_session, before)


def _check_rollback_guards(client: TestClient, path: str, receipt: str, restore: Mock) -> None:
    rollback = {"reason": "业务异常", "confirmation": "确认回退软件包", "rollback_id": receipt}
    for extra, status in [
        ({"confirmation": "确认更新软件包"}, 400), ({"reason": "  "}, 400),
        ({"rollback_id": "a" * 32}, 409), ({"target_version": "1.0"}, 422),
    ]:
        assert client.post(path + "rollback", json={**rollback, **extra}).status_code == status
    principal = client.app.dependency_overrides.pop(require_admin)
    assert client.post(path + "rollback", json=rollback).status_code == 403
    assert not client.get("/api/v1/patches").json()[0].get("rollback_id")
    client.app.dependency_overrides[require_admin] = principal
    restore.assert_not_called()


def _check_restored(client: TestClient, session: Session, before: str) -> None:
    session.expire_all()
    case = session.get(VulnerabilityCase, "patch-case")
    assert case and case.status == "open"
    assert case.audit_history[-2]["status"] == "patch_rolled_back"
    assert case.audit_history[-2]["operator"] == "admin-test"
    item = client.get("/api/v1/patches").json()[0]
    assert item["verified_version"] == before and not item["rollback_enabled"]
    assert not item["execution_enabled"]


@pytest.mark.parametrize("status", ["pending_verification", "patch_uncertain", "patch_applied"])
def test_manual_or_unverified_change_cannot_be_rolled_back(
    client: TestClient, database_session: Session, monkeypatch: pytest.MonkeyPatch, status: str,
) -> None:
    _seed_patch_target(database_session)
    case = database_session.get(VulnerabilityCase, "patch-case")
    assert case
    case.status = "pending_verification"
    case.audit_history = [{"status": status, "finding_id": "patch-finding"}]
    database_session.commit()
    client.app.dependency_overrides[require_admin] = lambda: AuthPrincipal("admin-test", "admin", None, "session")
    apply = Mock()
    monkeypatch.setattr(patch_execution, "_apply", apply)
    assert not client.get("/api/v1/patches").json()[0].get("rollback_enabled")
    assert client.post("/api/v1/patches/patch-finding/rollback", json={
        "reason": "业务异常", "confirmation": "确认回退软件包", "rollback_id": "a" * 32,
    }).status_code == 409
    apply.assert_not_called()


def test_same_case_with_multiple_packages_cannot_be_approved_or_changed(
    client: TestClient, database_session: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_patch_target(database_session)
    finding = database_session.get(VulnerabilityFinding, "patch-finding")
    assert finding
    database_session.add(VulnerabilityFinding(**{
        **{column.name: getattr(finding, column.name) for column in finding.__table__.columns},
        "id": "other-package", "package_name": "other",
    }))
    database_session.commit()
    client.app.dependency_overrides[require_admin] = lambda: AuthPrincipal("admin-test", "admin", None, "session")
    apply = Mock()
    monkeypatch.setattr(patch_execution, "_apply", apply)
    item = client.get("/api/v1/patches").json()[0]
    assert not item["execution_enabled"] and "多个软件包" in item["target_version_issue"]
    path = "/api/v1/patches/patch-finding/"
    for action, phrase in [("approve", "APPROVE patch-finding"), ("execute", "确认更新软件包")]:
        response = client.post(path + action, json={"reason": "业务维护", "confirmation": phrase})
        assert response.status_code == 409 and "多个软件包" in response.json()["detail"]
    apply.assert_not_called()


@pytest.mark.parametrize("action", ["approve", "rollback"])
def test_change_leaves_another_package_on_same_asset_untouched(
    client: TestClient, database_session: Session, monkeypatch: pytest.MonkeyPatch, action: str,
) -> None:
    _seed_patch_target(database_session)
    finding = database_session.get(VulnerabilityFinding, "patch-finding")
    case = database_session.get(VulnerabilityCase, "patch-case")
    asset = database_session.get(Asset, "patch-asset")
    assert finding and case and asset
    other = VulnerabilityCase(id="other-case", asset_id=asset.id, asset_name=asset.name,
                              cve_id="CVE-2026-0002", status="open", audit_history=[])
    database_session.add_all([other, VulnerabilityFinding(**{
        **{column.name: getattr(finding, column.name) for column in finding.__table__.columns},
        "id": "other", "case_id": other.id, "cve_id": other.cve_id, "package_name": "other",
    })])
    payload = {"reason": "业务维护", "confirmation": "APPROVE patch-finding"}
    if action == "approve":
        finding.installed_version, finding.fixed_version = "1.0", "1.1"
    else:
        client.app.dependency_overrides[require_admin] = lambda: AuthPrincipal("qa", "admin", None, "session")
        change = rpm_patch.PackageChange("openssl", finding.installed_version, "0:" + finding.fixed_version, "x86_64", "dnf")
        event = patch_history.verified_event(asset, finding, change, "SHA256:synthetic")
        case.status = "pending_verification"
        case.audit_history = [{**event, "status": "patch_applied"}, {"status": "pending_verification"}]
        payload.update(confirmation="确认回退软件包", rollback_id=str(event["change_id"]))
    apply = Mock(return_value=("applied", "已回退"))
    monkeypatch.setattr(patch_execution, "_apply", apply)
    database_session.commit()
    assert client.post(f"/api/v1/patches/patch-finding/{action}", json=payload).status_code == 200
    database_session.expire_all()
    assert case.status == ("open" if action == "rollback" else "pending_verification")
    assert other.status == "open" and other.audit_history == []
    assert apply.call_count == int(action == "rollback")
