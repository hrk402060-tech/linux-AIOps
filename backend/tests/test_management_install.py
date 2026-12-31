import importlib.util
from pathlib import Path
import sys
from unittest.mock import MagicMock

import pytest

scripts = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(scripts))
try:
    spec = importlib.util.spec_from_file_location("station", scripts / "management_install.py")
    assert spec and spec.loader
    station = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(station)
finally:
    sys.path.pop(0)


def test_station_refuses_existing_directory_and_symbolic_target(tmp_path: Path) -> None:
    existing = tmp_path / "operator"
    existing.mkdir()
    original = existing / "original"
    original.write_bytes(b"must be kept")
    with pytest.raises(ValueError):
        station.new_home(existing)
    assert original.read_bytes() == b"must be kept"
    with pytest.raises(ValueError):
        station.new_home(Path("relative"))


def test_public_port_and_local_origin_are_validated() -> None:
    assert station.origin("127.0.0.1", 18088) == "http://127.0.0.1:18088"
    for address, port in [("0.0.0.0", 8000), ("user@localhost", 80), ("127.0.0.1", 0), ("127.0.0.1", 65536)]:
        with pytest.raises(ValueError):
            station.origin(address, port)


def test_gateway_retries_connection_reset_during_first_start(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = sys.modules["management_runtime"]
    gateway = MagicMock()
    response = MagicMock()
    response.__enter__.return_value.status = 200
    response.__enter__.return_value.read.return_value = b'<script src="/assets/manager.js">'
    gateway.open.side_effect = [ConnectionResetError(), response, response]
    monkeypatch.setattr(runtime, "build_opener", lambda *_: gateway)
    monkeypatch.setattr(runtime.time, "sleep", lambda *_: None)
    runtime.wait_web({"bind": "127.0.0.1", "port": 18088})
    assert gateway.open.call_count == 3


def test_bundle_verification_rejects_missing_changed_or_escaped_files(tmp_path: Path) -> None:
    import hashlib
    import json

    content = tmp_path / "empty.dump"
    content.write_bytes(b"tested")
    sha = hashlib.sha256(content.read_bytes()).hexdigest()
    manifest = tmp_path / "files.json"
    manifest.write_text(json.dumps({"empty.dump": sha}))
    station.verify_files(tmp_path)
    unknown = tmp_path / "extra.py"
    unknown.write_bytes(b"not tracked")
    with pytest.raises(ValueError):
        station.verify_files(tmp_path)
    unknown.unlink()
    manifest.write_text(json.dumps({str(content): sha}))
    with pytest.raises(ValueError):
        station.verify_files(tmp_path)
    manifest.write_text(json.dumps({"empty.dump": sha}))
    content.write_bytes(b"different")
    with pytest.raises(ValueError):
        station.verify_files(tmp_path)
    content.unlink()
    with pytest.raises(ValueError):
        station.verify_files(tmp_path)
    manifest.write_text(json.dumps({"../outside": sha}))
    with pytest.raises(ValueError):
        station.verify_files(tmp_path)
