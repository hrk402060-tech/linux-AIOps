import base64
import hashlib
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from src.models.cmdb import CmdbChangeAudit
from src.services import terminal_exchange as exchange, terminal_managed
from test_terminal_api import FakeShell
from test_terminal_operations import fingerprint, profile
from test_terminal_runtime_authorization import prepare_terminal


def request(action: str, **payload: object) -> dict:
    return {"type": "file", "direction": "blocks", "id": "n1", "action": action, **payload}


@pytest.mark.parametrize("action,payload", [
    ("list", {"page": 0}), ("list", {"page": True}), ("list", {"page": 1, "path": "/etc"}),
    ("stat", {"name": "../escape"}), ("stat", {"name": ".hidden"}), ("stat", {"name": "a/b"}),
    ("status", {"name": "x", "size": 134217729, "digest": "a"*64}),
    ("status", {"name": "x", "size": True, "digest": "a"*64}),
    ("status", {"name": "x", "size": 7, "digest": "bad"}),
    ("get", {"name": "x", "offset": -1, "stamp": "a"*64}),
    ("put", {"name": "x", "size": 1, "digest": "a"*64, "offset": 1, "stamp": "a"*64, "data": "YQ=="}),
    ("delete", {"name": "x"}),
])
def test_invalid_frames_never_reach_remote(action: str, payload: dict) -> None:
    with pytest.raises(ValueError):
        exchange.parse(request(action, **payload))


def test_digest_fallback_is_per_socket_sequential_and_bounded() -> None:
    context = exchange.HashStream()
    first = request("hash", offset=0, size=4, data="YWJj")
    assert context.append(exchange.parse(first))["offset"] == 3
    last = exchange.parse(request("hash", offset=3, size=4, data="ZA=="))
    with pytest.raises(ValueError):
        exchange.HashStream().append(last)
    assert context.append(last)["digest"] == hashlib.sha256(b"abcd").hexdigest()
    with pytest.raises(ValueError):
        context.append(last)
    with pytest.raises(ValueError):
        exchange.parse(request("hash", offset=0, size=2**24, data=base64.b64encode(b"x"*524289).decode()))


def test_equal_source_resumes_only_for_matching_operator_and_endpoint() -> None:
    envelope = exchange.parse(request("status", name="报告.txt", size=2, digest="a"*64))
    key = exchange.stage_id("user", "asset", "pin", envelope)
    for target in [("user2", "asset", "pin"), ("user", "asset2", "pin"), ("user", "asset", "pin2")]:
        assert exchange.stage_id(*target, envelope) != key
    assert exchange.stage_id("user", "asset", "pin", {**envelope, "digest": "b"*64}) != key


def test_blocks_require_current_grant_and_private_audit(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    user, uid, ticket = prepare_terminal(client)
    monkeypatch.setenv("TERMINAL_MANAGED_TARGETS_JSON", profile(uid, fingerprint(client, uid)))
    output = {"entries": [{"name": "private.txt", "size": 2}], "total": 1}
    with patch.object(terminal_managed, "open_managed", return_value=FakeShell()), \
            patch.object(exchange, "exchange", return_value=output) as execute:
        with client.websocket_connect("/api/v1/terminal/ws") as ws:
            ws.send_json({"type": "auth", "ticket": ticket["ticket"]})
            assert ws.receive_json()["blocks"] is True
            ws.receive_json()
            ws.send_json(request("list", page=1))
            assert ws.receive_json() == {"type": "file_block", "id": "n1", "result": output}
            ws.send_json(request("stat", name="../private.txt"))
            assert ws.receive_json()["type"] == "file_error"
            from src.models.asset_access import UserAssetAccess
            with client.app.state.session_factory() as db:
                grant = db.scalar(select(UserAssetAccess).where(UserAssetAccess.user_id == user["id"]))
                grant.can_ssh = False
                db.commit()
            ws.send_json(request("list", page=1))
            assert ws.receive_json()["reason"] == "revoked"
    assert execute.call_count == 1
    with client.app.state.session_factory() as db:
        audit = db.scalars(select(CmdbChangeAudit).where(CmdbChangeAudit.entity_id == ticket["session_id"])).all()
        assert any(row.action == "file_list" for row in audit)
        assert "private.txt" not in str([row.after_snapshot for row in audit])
