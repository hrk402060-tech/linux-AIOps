#!/usr/bin/env python3
"""Split Alertmanager batches and sign one bounded request per alert."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from secrets import token_urlsafe
import time
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

MAX_BODY_BYTES = 256 * 1024
MAX_ALERTS = 100
MAX_TOKEN_BYTES = 256
TOKEN_PATTERN = re.compile(rb"[A-Za-z0-9_-]{32,%d}" % MAX_TOKEN_BYTES)


class RelayError(ValueError):
    """Raised when an upstream payload cannot be safely relayed."""


class DeliveryError(Exception):
    def __init__(self, *, retryable: bool) -> None:
        super().__init__("Platform alert delivery failed")
        self.retryable = retryable


def _text(value: object) -> str:
    return str(value).strip() if value is not None else ""


def split_alerts(payload: object) -> list[dict[str, Any]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("alerts"), list):
        raise RelayError("Alertmanager payload must contain an alerts array")
    alerts = payload["alerts"]
    if not 1 <= len(alerts) <= MAX_ALERTS:
        raise RelayError("Alert batch size is outside the allowed range")
    receiver = _text(payload.get("receiver"))
    group_key = _text(payload.get("groupKey"))
    result: list[dict[str, Any]] = []
    for item in alerts:
        if not isinstance(item, dict):
            raise RelayError("Alert entry must be an object")
        status = _text(item.get("status") or payload.get("status") or "firing")
        if status not in {"firing", "resolved"}:
            raise RelayError("Alert status must be firing or resolved")
        result.append({
            "receiver": receiver,
            "groupKey": group_key,
            "status": status,
            "alerts": [item],
        })
    return result


def sign_payload(secret: str, payload: object, *, timestamp: int | None = None) -> tuple[bytes, dict[str, str]]:
    if not secret:
        raise RelayError("Relay secret is not configured")
    request_time = str(timestamp if timestamp is not None else int(time.time()))
    nonce = token_urlsafe(24)
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    message = request_time.encode() + b"." + nonce.encode() + b"." + raw
    digest = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return raw, {
        "Content-Type": "application/json",
        "X-Alert-Timestamp": request_time,
        "X-Alert-Nonce": nonce,
        "X-Alert-Signature": f"sha256={digest}",
    }


def forward(target_url: str, secret: str, payload: dict[str, Any], timeout: float = 10) -> int:
    raw, headers = sign_payload(secret, payload)
    request = Request(target_url, data=raw, method="POST", headers=headers)
    try:
        with urlopen(request, timeout=timeout) as response:
            status = int(response.status)
            if not 200 <= status < 300:
                raise DeliveryError(retryable=status >= 500)
            return status
    except HTTPError as exc:
        exc.close()
        raise DeliveryError(retryable=exc.code >= 500 or exc.code in {408, 429}) from exc
    except OSError as exc:
        raise DeliveryError(retryable=True) from exc


def deliver_batch(
    target: str, secret: str, items: list[dict[str, Any]], timeout: float,
) -> tuple[int, dict[str, object]]:
    accepted = rejected = 0
    for item in items:
        try:
            forward(target, secret, item, timeout)
        except DeliveryError as exc:
            if exc.retryable:
                # Alertmanager retries the batch, including items we already sent.
                return 503, {"accepted": accepted, "rejected": rejected,
                             "error": "relay_upstream_unavailable"}
            rejected += 1
        else:
            accepted += 1
    if rejected:
        return 422, {"accepted": accepted, "rejected": rejected}
    return 202, {"accepted": accepted}


@dataclass(frozen=True)
class RelayConfig:
    target: str
    secret: str = field(repr=False)
    timeout: float
    inbound_token: bytes = field(repr=False)


def _read_inbound_token() -> bytes:
    filename = os.environ.get("ALERT_RELAY_INBOUND_TOKEN_FILE", "").strip()
    if not filename:
        raise RelayError("ALERT_RELAY_INBOUND_TOKEN_FILE is required")
    try:
        with Path(filename).open("rb") as source:
            raw = source.read(MAX_TOKEN_BYTES + 3)
    except OSError as exc:
        raise RelayError("Cannot read the relay inbound token file") from exc
    token = raw.removesuffix(b"\n").removesuffix(b"\r")
    if not TOKEN_PATTERN.fullmatch(token):
        raise RelayError("The relay inbound token must be 32 to 256 URL-safe ASCII characters")
    return token


def load_config() -> RelayConfig:
    target = os.environ.get("ALERT_RELAY_TARGET_URL", "").strip()
    secret = os.environ.get("ALERT_RELAY_SECRET", "")
    try:
        timeout = min(30.0, max(1.0, float(os.environ.get("ALERT_RELAY_TIMEOUT_SECONDS", "10"))))
    except ValueError as exc:
        raise RelayError("Invalid relay timeout") from exc
    if not target or not secret:
        raise RelayError("Relay target and secret are required")
    token = _read_inbound_token()
    if hmac.compare_digest(token, secret.encode("utf-8")):
        raise RelayError("The inbound token and platform signing secret must be different")
    return RelayConfig(target, secret, timeout, token)


class RelayServer(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], config: RelayConfig) -> None:
        self.config = config
        super().__init__(address, RelayHandler)


class RelayHandler(BaseHTTPRequestHandler):
    server_version = "LinuxOpsAlertRelay/1.1"
    server: RelayServer
    timeout = 10

    def do_GET(self) -> None:
        if self.path != "/healthz":
            self.send_error(404)
            return
        self._write_json(200, {"status": "ok"})

    def do_POST(self) -> None:
        if self.path != "/alertmanager":
            self.send_error(404)
            return
        config = self.server.config
        if not self._is_authorized(config.inbound_token):
            self._write_json(401, {"error": "relay_unauthorized"})
            return
        try:
            requests = split_alerts(self._read_payload())
        except TimeoutError:
            self._write_json(408, {"error": "relay_request_timeout"})
            return
        except (ValueError, RecursionError):
            self._write_json(400, {"error": "relay_invalid_payload"})
            return
        status, result = deliver_batch(config.target, config.secret, requests, config.timeout)
        self._write_json(status, result)

    def _is_authorized(self, token: bytes) -> bool:
        headers = self.headers.get_all("Authorization", [])
        if len(headers) != 1:
            return False
        scheme, _, credential = headers[0].partition(" ")
        return scheme.lower() == "bearer" and hmac.compare_digest(credential.encode("latin-1"), token)

    def _read_payload(self) -> object:
        lengths = self.headers.get_all("Content-Length", [])
        if "Transfer-Encoding" in self.headers or len(lengths) != 1:
            raise RelayError("Request framing is invalid")
        if not re.fullmatch(r"[0-9]{1,6}", lengths[0]):
            raise RelayError("Request framing is invalid")
        length = int(lengths[0])
        if not 1 <= length <= MAX_BODY_BYTES:
            raise RelayError("Request body size is invalid")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise RelayError("Request body is incomplete")
        return json.loads(raw)

    def log_message(self, _format: str, *_args: object) -> None:
        return

    def _write_json(self, status: int, payload: object) -> None:
        raw = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        if status == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        self.end_headers()
        self.wfile.write(raw)


def main() -> None:
    host = os.environ.get("ALERT_RELAY_LISTEN_HOST", "0.0.0.0")
    try:
        port = int(os.environ.get("ALERT_RELAY_LISTEN_PORT", "8080"))
    except ValueError as exc:
        raise SystemExit("Invalid relay listen port") from exc
    if not 1 <= port <= 65535:
        raise SystemExit("Invalid relay listen port")
    try:
        config = load_config()
    except RelayError as exc:
        raise SystemExit(str(exc)) from None
    with RelayServer((host, port), config) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
