import base64
from collections.abc import Iterator
import hashlib
import importlib
import json
from pathlib import Path
import secrets
import sys
from types import ModuleType
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from src.management_app import create_app
from src.models.platform_setting import PlatformSetting
from test_management_app import settings, sign_in


@pytest.fixture
def owner(tmp_path: Path) -> Iterator[TestClient]:
    config = settings(tmp_path)
    with TestClient(create_app(config)) as client:
        sign_in(client, "owner", config.auth_bootstrap_password.get_secret_value())
        yield client


def test_status_only_displays_checked_relocation_metadata(owner: TestClient) -> None:
    path = "/api/v1/system/status"
    assert "relocation" not in owner.get(path).json()
    event = dict(source_suffix="ea961103", artifacts=2, tables=84, rows=26,
                 backed_up_at="2026-10-01T09:31:02Z", restored_at="2026-10-02T01:00:00Z")
    with owner.app.state.session_factory() as db:
        item = PlatformSetting(key="management.relocation", value=json.dumps(event))
        db.add(item)
        db.commit()
        assert owner.get(path).json()["relocation"] == event
        for raw in ["not json", json.dumps({**event, "rows": False}), json.dumps({**event, "extra": "private"}),
                    json.dumps({**event, "restored_at": "2025-12-26T12:00:00Z"})]:
            item.value = raw
            db.commit()
            result = owner.get(path)
            assert result.status_code == 200 and result.json()["relocation"] == {"status": "invalid"}
            assert "private" not in result.text


def tool(name: str) -> ModuleType:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    try:
        return importlib.import_module(name)
    finally:
        sys.path.pop(0)


def test_relocation_has_separate_site_and_key_binding(tmp_path: Path) -> None:
    exchange = tool("management_exchange")
    key = base64.b64encode(secrets.token_bytes(32)).decode()
    source = secrets.token_hex(16)
    other = secrets.token_hex(16)
    pin = exchange.write_receipt(tmp_path, source, "c" * 64, [], key)
    receipt = tmp_path / "transfer.json"
    assert key not in receipt.read_text() and "db_password" not in receipt.read_text()
    assert exchange.read_receipt(tmp_path, pin, source, key)["database"] == "c" * 64
    for address, digest, master in [(other, pin, key), (source, "0" * 64, key),
                                    (source, pin, base64.b64encode(secrets.token_bytes(32)).decode())]:
        with pytest.raises(ValueError):
            exchange.read_receipt(tmp_path, digest, address, master)
    original = json.loads(receipt.read_bytes())
    receipt.write_text(json.dumps({**original, "database": "e" * 64}))
    new_pin = hashlib.sha256(receipt.read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        exchange.read_receipt(tmp_path, new_pin, source, key)


def test_existing_target_is_never_touched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    transfer = tool("management_transfer")
    provision = Mock(side_effect=AssertionError("database must not be created"))
    monkeypatch.setattr(transfer, "provision_db", provision)
    marker = tmp_path / "existing"
    marker.write_text("keep")
    with pytest.raises(ValueError, match="unused"):
        transfer.receive(tmp_path, tmp_path / "package", "a" * 32, "0" * 64, "bad", "127.0.0.1", 18088, 2)
    assert marker.read_text() == "keep"
    provision.assert_not_called()


def test_wrong_site_or_cutover_confirmation_never_starts_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    transfer = tool("management_transfer")
    start = Mock(side_effect=AssertionError("unexpected launch"))
    monkeypatch.setattr(transfer, "docker", start)
    monkeypatch.setattr(transfer.recovery, "serve", start)
    with pytest.raises(ValueError, match="offline source"):
        transfer.activate(tmp_path, {"phase": "staged", "source": "1" * 32}, "2" * 32)
    with pytest.raises(ValueError, match="abandoned"):
        transfer.resume(tmp_path, {"phase": "parked", "transfer_sha256": "3" * 64}, "4" * 64)
    start.assert_not_called()


def test_failed_media_copy_unparks_station_and_publishes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    transfer = tool("management_transfer")
    home = tmp_path / "source"
    home.mkdir()
    (home / "private.json").write_text(json.dumps({"master": base64.b64encode(secrets.token_bytes(32)).decode()}))
    state = {"phase": "ready", "active": "a", "slots": {"a": {"db": "db"}}, "id": "a" * 32}
    pause, resumed = Mock(), Mock()
    monkeypatch.setattr(transfer.recovery, "pause", pause)
    monkeypatch.setattr(transfer.recovery, "serve", resumed)
    monkeypatch.setattr(transfer.station, "persist", Mock())
    monkeypatch.setattr(transfer, "_idle", Mock())
    monkeypatch.setattr(transfer.pg, "backup", Mock(return_value={"manifest_sha256": "a" * 64}))
    monkeypatch.setattr(transfer, "export_media", Mock(side_effect=ValueError("artifact missing")))
    with pytest.raises(ValueError, match="artifact missing"):
        transfer.export_station(home, state, tmp_path / "export", state["id"])
    pause.assert_called_once()
    resumed.assert_called_once()
    assert state["phase"] == "ready" and not (tmp_path / "export").exists()
