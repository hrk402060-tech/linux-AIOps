from hashlib import sha256
import importlib.util
import sys
from pathlib import Path
from unittest.mock import Mock
import json
from datetime import datetime, timedelta, timezone
from types import ModuleType

import pytest


@pytest.fixture()
def runner():
    script = Path(__file__).resolve().parents[2] / "scripts" / "execution_node.py"
    spec = importlib.util.spec_from_file_location("execution_node", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.skipif(sys.platform != "linux", reason="Linux no-follow archive check")
def test_archive_check_and_allowlist(runner, tmp_path: Path) -> None:
    archive = tmp_path / "archive"
    archive.write_bytes(b"batch-1")
    approved = {"daily": {"path": str(archive), "sha256": sha256(b"batch-1").hexdigest()}}
    config = {"archives": approved, "services": {}}
    assert runner.perform(config, "archive", "daily") == {"verified": True, "bytes": 7}
    archive.write_bytes(b"batch-2")
    assert not runner.perform(config, "archive", "daily")["verified"]
    alias = tmp_path / "link"
    alias.symlink_to(archive)
    approved["daily"]["path"] = str(alias)
    with pytest.raises(ValueError):
        runner.perform(config, "archive", "daily")
    with pytest.raises(KeyError):
        runner.perform(config, "archive", str(archive))
    with pytest.raises(ValueError):
        runner.perform(config, "script", "daily")


def test_runner_never_resends_an_unconfirmed_result(runner) -> None:
    call = Mock(side_effect=[{"id": "one", "kind": "service", "alias": "not-approved", "lease": "a" * 43},
                             TimeoutError()])
    with pytest.raises(TimeoutError):
        runner.cycle({"services": {}, "archives": {}}, call)
    assert call.call_count == 2
    assert call.call_args.args == ("complete", {"id": "one", "lease": "a" * 43, "error": "not_configured"})


@pytest.mark.parametrize("url", ["http://external.example.org", "https://user@localhost",
                                  "https://example.org/path", "https://example.org/#fragment"])
def test_node_url_is_a_trusted_origin_only(runner, url: str) -> None:
    with pytest.raises(ValueError):
        runner.validate_origin(url)


@pytest.mark.skipif(sys.platform != 'linux', reason='private records and Unix socket')
def test_business_files_and_http(runner: ModuleType, tmp_path: Path) -> None:
    import socketserver
    import threading
    from http.server import BaseHTTPRequestHandler

    class Health(BaseHTTPRequestHandler):
        def address_string(self) -> str:
            return "local"

        def do_GET(self) -> None:
            assert self.path == '/health'
            self.send_response(204)
            self.end_headers()

    path = tmp_path / 'receipt.json'
    path.touch(mode=0o600)
    config = {'batches': {'billing': {'path': str(path), 'max_age_seconds': 3600}},
              'businesses': {'orders': str(tmp_path / 'app.sock')}}
    for hours, value, expected in [(0, 'ok', 'ok'), (3, 'ok', 'stale'), (0, 'failed', 'failed')]:
        stamp = datetime.now(timezone.utc) - timedelta(hours=hours)
        path.write_text(json.dumps({'finished_at': stamp.isoformat(), 'status': value}))
        assert runner.perform(config, 'batch', 'billing')['batch_state'] == expected
    with socketserver.UnixStreamServer(config['businesses']['orders'], Health) as app:
        thread = threading.Thread(target=app.handle_request, daemon=True)
        thread.start()
        assert runner.perform(config, 'business', 'orders')['http_status'] == 204
        thread.join(3)
    with pytest.raises(KeyError):
        runner.perform(config, 'business', '/tmp/arbitrary')
