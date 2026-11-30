import json
from http.client import HTTPConnection
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import Mock, patch
import unittest
from urllib.error import HTTPError, URLError

from alert_relay import (
    DeliveryError,
    RelayError,
    RelayServer,
    deliver_batch,
    forward,
    load_config,
    sign_payload,
    split_alerts,
)


class AlertRelayTests(unittest.TestCase):
    def test_splits_batches_without_dropping_alerts(self) -> None:
        payload = {
            "status": "firing",
            "receiver": "ops",
            "alerts": [
                {"status": "firing", "fingerprint": "one"},
                {"status": "resolved", "fingerprint": "two"},
            ],
        }
        result = split_alerts(payload)
        self.assertEqual([item["alerts"][0]["fingerprint"] for item in result], ["one", "two"])
        self.assertEqual([item["status"] for item in result], ["firing", "resolved"])

    def test_rejects_invalid_batch(self) -> None:
        with self.assertRaises(RelayError):
            split_alerts({"alerts": [{"status": "unknown"}]})
        with self.assertRaises(RelayError):
            split_alerts({"alerts": []})

    def test_signature_matches_platform_contract(self) -> None:
        raw, headers = sign_payload("secret", {"alerts": []}, timestamp=1_700_000_000)
        expected_body = json.dumps({"alerts": []}, separators=(",", ":"), ensure_ascii=False).encode()
        self.assertEqual(raw, expected_body)
        self.assertTrue(headers["X-Alert-Signature"].startswith("sha256="))
        self.assertEqual(len(headers["X-Alert-Nonce"]), 32)

    @patch("alert_relay.urlopen")
    def test_forward_uses_bounded_timeout_and_signed_headers(self, opener: Mock) -> None:
        response = Mock(status=202)
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        opener.return_value = response
        self.assertEqual(forward("http://relay.invalid/alerts", "secret", {"status": "firing"}, 3), 202)
        request = opener.call_args.args[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(opener.call_args.kwargs["timeout"], 3)
        self.assertTrue(request.get_header("X-alert-signature").startswith("sha256="))

    @patch("alert_relay.urlopen")
    def test_permanent_rejection_does_not_skip_following_alert(self, opener: Mock) -> None:
        response = opener.return_value.__enter__.return_value
        response.status = 201
        opener.side_effect = [
            HTTPError("http://backend.invalid", 422, "private details", {}, None),
            opener.return_value,
        ]
        items = split_alerts({"alerts": [{"fingerprint": "bad"}, {"fingerprint": "good"}]})

        self.assertEqual(deliver_batch("http://backend.invalid", "secret", items, 3),
                         (422, {"accepted": 1, "rejected": 1}))
        self.assertEqual(opener.call_count, 2)

    @patch("alert_relay.urlopen")
    def test_retryable_failure_after_partial_delivery(self, opener: Mock) -> None:
        opener.return_value.__enter__.return_value.status = 201
        items = split_alerts({"alerts": [{"fingerprint": "one"}, {"fingerprint": "two"}]})
        for failure in (
            HTTPError("http://backend.invalid", 503, "unavailable", {}, None),
            HTTPError("http://backend.invalid", 429, "busy", {}, None),
            HTTPError("http://backend.invalid", 408, "timeout", {}, None),
            URLError("private network details"),
            TimeoutError(),
        ):
            with self.subTest(failure=failure):
                opener.side_effect = [opener.return_value, failure]
                self.assertEqual(deliver_batch("http://backend.invalid", "secret", items, 3),
                                 (503, {"accepted": 1, "rejected": 0,
                                        "error": "relay_upstream_unavailable"}))

    @patch("alert_relay.urlopen")
    def test_successful_batch_accepts_created_and_duplicate_responses(self, opener: Mock) -> None:
        opener.return_value.__enter__.return_value.status = 200
        items = split_alerts({"alerts": [{"fingerprint": "one"}]})

        self.assertEqual(deliver_batch("http://backend.invalid", "secret", items, 3),
                         (202, {"accepted": 1}))


class RelayAuthTests(unittest.TestCase):
    def setUp(self) -> None:
        token_dir = TemporaryDirectory()
        self.addCleanup(token_dir.cleanup)
        self.token_file = Path(token_dir.name) / "token"
        self.token = token_urlsafe(32)
        self.token_file.write_text(self.token + "\n", encoding="ascii")
        variables = patch.dict("os.environ", {
            "ALERT_RELAY_TARGET_URL": "http://backend.invalid/alerts",
            "ALERT_RELAY_SECRET": token_urlsafe(32),
            "ALERT_RELAY_INBOUND_TOKEN_FILE": str(self.token_file),
        }, clear=True)
        variables.start()
        self.addCleanup(variables.stop)

    def test_config_rejects_invalid_credential_files(self) -> None:
        for contents in (None, b"", b"x" * 31, b"x" * 257, b"\xff" * 40,
                         self.token.encode() + b"\n" + self.token.encode()):
            with self.subTest(contents=contents):
                self.token_file.unlink(missing_ok=True)
                if contents is not None:
                    self.token_file.write_bytes(contents)
                with self.assertRaises(RelayError):
                    load_config()

    def test_config_rejects_missing_setting_or_reused_signing_secret(self) -> None:
        for change in ({"ALERT_RELAY_INBOUND_TOKEN_FILE": ""},
                       {"ALERT_RELAY_SECRET": self.token}):
            with self.subTest(setting=next(iter(change))), patch.dict("os.environ", change):
                with self.assertRaises(RelayError):
                    load_config()

    def _post(self, server: RelayServer, headers: list[tuple[str, str]], body: bytes) -> tuple[int, str | None]:
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        try:
            conn.putrequest("POST", "/alertmanager")
            for name, value in headers:
                conn.putheader(name, value)
            conn.endheaders(body)
            with conn.getresponse() as response:
                response.read()
                return response.status, response.getheader("WWW-Authenticate")
        finally:
            conn.close()

    @patch("alert_relay.forward")
    def test_authentication_precedes_payload_read_and_delivery(self, deliver: Mock) -> None:
        valid = ("Authorization", f"Bearer {self.token}")
        length = ("Content-Length", "65536")
        with RelayServer(("127.0.0.1", 0), load_config()) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for auth in ([], [("Authorization", "Bearer wrong")], [valid, valid],
                             [("Authorization", f"Basic {self.token}")]):
                    self.assertEqual(self._post(server, [length, *auth], b""), (401, "Bearer"))
                deliver.assert_not_called()
                body = b'{"alerts":[{"fingerprint":"one"}]}'
                length = ("Content-Length", str(len(body)))
                for invalid_headers in ([length, length], [length, ("Transfer-Encoding", "chunked")]):
                    self.assertEqual(self._post(server, [valid, *invalid_headers], body), (400, None))
                deliver.assert_not_called()
                self.assertEqual(self._post(server, [valid, length], body), (202, None))
                deliver.assert_called_once()
                deliver.side_effect = DeliveryError(retryable=True)
                self.assertEqual(self._post(server, [valid, length], body), (503, None))
            finally:
                server.shutdown()
                thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
