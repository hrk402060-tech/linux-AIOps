"""Revalidate authorized JSON responses without storing them on the server."""

from hashlib import sha256
import json

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.auth import AuthPrincipal


PRIVATE_READS = frozenset({
    "/api/v1/dashboard", "/api/v1/dashboard/attention", "/api/v1/assets", "/api/v1/alerts",
    "/api/v1/events", "/api/v1/monitoring/summary", "/api/v1/incidents",
})


def _validator(scope: Scope, principal: AuthPrincipal, body: bytes) -> str:
    identity = (
        principal.auth_type, principal.user_id, principal.role,
        scope["state"].get("read_scope"),
        sorted(principal.permissions) if principal.permissions is not None else None,
        scope["path"], scope["query_string"].decode("latin-1"),
    )
    digest = sha256(json.dumps(identity).encode())
    digest.update(body)
    return f'"{digest.hexdigest()}"'


def _apply_validator(scope: Scope, start: Message, message: Message) -> None:
    principal = scope.get("state", {}).get("auth_principal")
    if not isinstance(principal, AuthPrincipal) or message.get("more_body", False):
        return
    headers = MutableHeaders(scope=start)
    tag = _validator(scope, principal, message["body"])
    headers["ETag"] = tag
    candidates = Headers(scope=scope).getlist("if-none-match")
    if not any(
        candidate.strip().removeprefix("W/") in (tag, "*")
        for line in candidates for candidate in line.split(",")
    ):
        return
    start["status"] = 304
    for name in ("content-length", "content-type", "content-encoding"):
        if name in headers:
            del headers[name]
    message["body"] = b""


class ConditionalReads:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("method") != "GET" or scope.get("path") not in PRIVATE_READS:
            await self.app(scope, receive, send)
            return
        start: Message | None = None

        async def send_validated(message: Message) -> None:
            nonlocal start
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "private, no-store"
                headers.add_vary_header("Authorization, Cookie")
                if message["status"] == 200 and headers.get("content-type") == "application/json":
                    start = message
                    return
            elif start is not None:
                # Only validate the final FastAPI representation after authorization.
                # Pass streaming responses through without buffering their contents.
                if message["type"] == "http.response.body":
                    _apply_validator(scope, start, message)
                await send(start)
                start = None
            await send(message)

        await self.app(scope, receive, send_validated)
