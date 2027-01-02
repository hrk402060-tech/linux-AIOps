import base64
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
import paramiko
import pytest
from sqlalchemy import select

from src.models.cmdb import CmdbChangeAudit
from src.models.ssh_host_key import SshHostKey
from src.services import terminal_files, terminal_managed
from test_terminal_api import FakeShell
from test_terminal_runtime_authorization import prepare_terminal
from test_user_asset_access import ADMIN, assign, create_asset


def profile(asset_id: str, fingerprint: str, jump: dict | None = None) -> str:
    return json.dumps({asset_id: {
        "host": "10.0.0.31", "port": 22, "fingerprint": fingerprint,
        "directory": "/srv/exchange/ops", "jump": jump,
    }})


def fingerprint(client: TestClient, asset_id: str) -> str:
    with client.app.state.session_factory() as db:
        return db.scalar(select(SshHostKey.fingerprint).where(SshHostKey.asset_id == asset_id))


def put(name: str, data: bytes = b"hi") -> dict:
    return {"type": "file", "id": "req1", "direction": "upload", "name": name,
            "data": base64.b64encode(data).decode()}


@pytest.mark.parametrize("name", ["../egress", "/etc/passwd", ".ssh", "x/y", "x\\y", "\n", "X" * 129])
def test_file_names_must_be_single_visible_components(name: str) -> None:
    with pytest.raises(ValueError):
        terminal_files.parse(put(name))


@pytest.mark.parametrize("message", [
    put("test", b"x" * 524289), {**put("test"), "data": "bad_"},
    {**put("test"), "directory": "/etc"}, {**put("test"), "direction": "download"},
])
def test_oversize_invalid_and_unexpected_fields_are_rejected(message: dict) -> None:
    with pytest.raises(ValueError):
        terminal_files.parse(message)


@pytest.mark.skipif(sys.platform != "linux", reason="The target-side file helper needs Linux openat")
def test_exact_helper_never_follows_symlinks_or_overwrites(tmp_path: Path) -> None:
    folder = tmp_path / "drop"
    folder.mkdir(mode=0o700)
    (tmp_path / "outside").write_bytes(b"other")
    (folder / "link").symlink_to(tmp_path / "outside")
    (folder / "alias").hardlink_to(tmp_path / "outside")
    (tmp_path / "fake").symlink_to(folder, target_is_directory=True)

    def exchange(name: str, body: bytes | None, root: Path = folder) -> bytes:
        request = terminal_files.FileOperation("r", name, body)
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-c", terminal_files.HELPER],
            input=terminal_files.encode(str(root), request), capture_output=True, timeout=5,
        )
        return result.stdout

    assert exchange("test.txt", b"\x00hi") == b"OK"
    assert exchange("test.txt", b"new") == b"EXISTS"
    assert exchange("test.txt", None) == b"OK\x00hi"
    for name in ["link", "alias", "..", "../outside"]:
        assert not exchange(name, None).startswith(b"OK")
        assert not exchange(name, b"new").startswith(b"OK")
    assert not exchange("other", b"abc", tmp_path / "fake").startswith(b"OK")
    assert not (folder / "other").exists()
    assert (tmp_path / "outside").read_bytes() == b"other"
    assert (folder / "test.txt").stat().st_mode & 0o777 == 0o600


def test_default_direct_connection_does_not_enable_files(client: TestClient) -> None:
    _, _, ticket = prepare_terminal(client)
    with patch("src.services.terminal_gateway.open_shell", return_value=FakeShell()):
        with client.websocket_connect("/api/v1/terminal/ws") as ws:
            ws.send_json({"type": "auth", "ticket": ticket["ticket"]})
            assert not ws.receive_json().get("files")
            assert ws.receive_json()["type"] == "output"
            ws.send_json(put("hello.txt"))
            assert ws.receive_json()["type"] == "file_error"


def test_managed_session_enforces_key_and_target_and_audits_no_content(client: TestClient, monkeypatch) -> None:
    _, asset_id, ticket = prepare_terminal(client)
    pin = fingerprint(client, asset_id)
    monkeypatch.setenv("TERMINAL_MANAGED_TARGETS_JSON", profile(asset_id, pin))
    with patch.object(terminal_managed, "open_managed", return_value=FakeShell()), \
            patch.object(terminal_files, "exchange", return_value=b"") as send:
        with client.websocket_connect("/api/v1/terminal/ws") as ws:
            ws.send_json({"type": "auth", "ticket": ticket["ticket"]})
            assert ws.receive_json()["files"] is True
            assert ws.receive_json()["type"] == "output"
            ws.send_json(put("private-file.txt", b"private-body"))
            assert ws.receive_json()["type"] == "file_done"
            ws.send_json(put("../outside"))
            assert ws.receive_json()["type"] == "file_error"
            with client.app.state.session_factory() as db:
                db.delete(db.scalar(select(SshHostKey).where(SshHostKey.asset_id == asset_id)))
                db.commit()
            ws.send_json(put("other.txt"))
            assert ws.receive_json()["type"] == "error"
            assert ws.receive_json()["reason"] == "revoked"
        send.assert_called_once()
    with client.app.state.session_factory() as db:
        from src.services.audit_log_sources import _cmdb_scope
        rows = db.scalars(select(CmdbChangeAudit).where(CmdbChangeAudit.entity_id == ticket["session_id"])).all()
        assert any(row.action == "upload" and row.after_snapshot["bytes"] == 12 for row in rows)
        assert "private-" not in str([r.after_snapshot for r in rows])
        audits = select(CmdbChangeAudit.id).where(CmdbChangeAudit.entity_id == ticket["session_id"])
        assert not db.scalar(audits.where(_cmdb_scope(set())))
        assert not db.scalar(audits.where(_cmdb_scope({"unassigned"})))
        assert db.scalar(audits.where(_cmdb_scope({asset_id})))


def test_missing_or_stale_managed_key_cannot_fall_back_to_direct(client: TestClient, monkeypatch) -> None:
    _, asset_id, _ = prepare_terminal(client)
    monkeypatch.setenv("TERMINAL_MANAGED_TARGETS_JSON", profile(asset_id, "SHA256:" + "A"*43))
    assert client.post("/api/v1/terminal/tickets", json={"asset_id": asset_id}).status_code == 409
    with client.app.state.session_factory() as db:
        db.delete(db.scalar(select(SshHostKey).where(SshHostKey.asset_id == asset_id)))
        db.commit()
    assert client.post("/api/v1/terminal/tickets", json={"asset_id": asset_id}).status_code == 409


def test_jump_requires_both_grants_and_revokes_on_loss(client: TestClient, monkeypatch) -> None:
    user, asset_id, _ = prepare_terminal(client)
    jump_id = create_asset(client, "jumper")
    jump_pin = fingerprint(client, jump_id)
    from src.models.asset import Asset
    with client.app.state.session_factory() as session:
        session.get(Asset, jump_id).host = "10.0.0.30"
        session.scalar(select(SshHostKey).where(SshHostKey.asset_id == jump_id)).host = "10.0.0.30"
        session.commit()
    jump = {"id": jump_id, "host": "10.0.0.30", "port": 22, "fingerprint": jump_pin}
    pin = fingerprint(client, asset_id)
    monkeypatch.setenv("TERMINAL_MANAGED_TARGETS_JSON", profile(asset_id, pin, jump))
    assert client.post("/api/v1/terminal/tickets", json={"asset_id": asset_id}).status_code == 403
    grant = {"asset_id": asset_id, "can_ssh": True}
    assert assign(client, user, [grant, {"asset_id": jump_id, "can_ssh": True}]).is_success
    assert client.post("/api/v1/terminal/tickets", headers=ADMIN, json={"asset_id": asset_id}).status_code == 403
    ticket = client.post("/api/v1/terminal/tickets", json={"asset_id": asset_id}).json()
    shell = FakeShell()
    with patch.object(terminal_managed, "open_managed", return_value=shell):
        with client.websocket_connect("/api/v1/terminal/ws") as ws:
            ws.send_json({"type": "auth", "ticket": ticket["ticket"]})
            assert ws.receive_json()["via_jump"] is True
            assert ws.receive_json()["type"] == "output"
            from src.models.asset_access import UserAssetAccess
            with client.app.state.session_factory() as db:
                db.scalar(select(UserAssetAccess).where(
                    UserAssetAccess.user_id == user["id"], UserAssetAccess.asset_id == jump_id,
                )).can_ssh = False
                db.commit()
            ws.send_json({"type": "input", "data": "hidden"})
            assert ws.receive_json()["type"] == "error"
    assert not shell.sent


def test_jump_pins_both_hops_and_closes_on_target_failure() -> None:
    from test_terminal_gateway import _asset, _credential
    jump = _asset()
    jump.host = "10.0.0.1"
    target = _asset(port=2222)
    first, second = Mock(), Mock()
    first_key, second_key = paramiko.RSAKey.generate(1024), paramiko.RSAKey.generate(1024)
    second.connect.side_effect = paramiko.SSHException("untrusted")
    with patch.object(paramiko, "SSHClient", side_effect=[first, second]), pytest.raises(paramiko.SSHException):
        terminal_managed.open_managed(
            terminal_managed.Endpoint(target, _credential(), "fixture", second_key),
            terminal_managed.Endpoint(jump, _credential(), "fixture", first_key), 80, 24,
        )
    first.get_host_keys().add.assert_called_once_with("10.0.0.1", first_key.get_name(), first_key)
    second.get_host_keys().add.assert_called_once_with("[10.0.0.50]:2222", second_key.get_name(), second_key)
    assert isinstance(second.set_missing_host_key_policy.call_args.args[0], paramiko.RejectPolicy)
    tunnel = first.get_transport().open_channel
    assert tunnel.call_args.args[1] == (target.host, 2222)
    assert second.connect.call_args.kwargs["sock"] is tunnel.return_value
    first.close.assert_called_once()
    second.close.assert_called_once()
