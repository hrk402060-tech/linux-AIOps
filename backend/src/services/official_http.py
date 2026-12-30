from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from email.message import Message
import errno
import gzip
from http.client import IncompleteRead
import json
import socket
import ssl
import time
from typing import BinaryIO, Protocol, TypeVar
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zlib

from src.services.knowledge import KnowledgeImportError

OFFICIAL_PATHS = {
    "ubuntu.com": ("/security/",),
    "usn.ubuntu.com": ("/",),
    "security-tracker.debian.org": ("/tracker/",),
    "salsa.debian.org": ("/security-tracker-team/security-tracker/",),
    "access.redhat.com": ("/hydra/rest/securitydata/",),
    "security.access.redhat.com": ("/data/",),
    "anas.openanolis.cn": ("/",),
    "errata.openanolis.cn": ("/",),
    "www.openeuler.org": ("/api-cve/cve-security-notice-server/securitynotice/",),
    "httpd.apache.org": ("/security/",),
    "nginx.org": ("/en/security_advisories.html", "/xml/en/security_advisories.xml"),
    "raw.githubusercontent.com": (
        "/CVEProject/cvelistV5/main/cves/",
        "/nginx/nginx.org/master/xml/en/security_advisories.xml",
    ),
}
_deadline = ContextVar[float | None]("official_download_deadline", default=None)
_T = TypeVar("_T")
_SIZE_ERROR = "官方漏洞源响应超过大小限制"


@contextmanager
def download_budget(seconds: int = 90) -> Iterator[None]:
    token = _deadline.set(time.monotonic() + seconds)
    try:
        yield
    finally:
        _deadline.reset(token)


def download_pool() -> ThreadPoolExecutor:
    # A batch shares its deadline even when its detail reads run in worker threads.
    return ThreadPoolExecutor(max_workers=4, initializer=_deadline.set, initargs=(_deadline.get(),))


def validate_url(url: str) -> None:
    parsed = urlsplit(url)
    prefixes = OFFICIAL_PATHS.get(parsed.hostname or "", ())
    if (
        parsed.scheme != "https" or parsed.username or parsed.password
        or parsed.port not in (None, 443)
        or not any(parsed.path.startswith(prefix) for prefix in prefixes)
    ):
        raise KnowledgeImportError("漏洞情报地址不在官方 HTTPS 来源列表中")


class OfficialRedirects(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: BinaryIO, code: int, msg: str,
        headers: Message, newurl: str,
    ) -> Request | None:
        validate_url(newurl)
        if urlsplit(req.full_url).hostname == "www.openeuler.org" and urlsplit(newurl).hostname != "www.openeuler.org":
            raise KnowledgeImportError("openEuler 官方接口发生非允许重定向")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Reader(Protocol):
    def read(self, size: int = -1) -> bytes: ...


class _BoundedReader:
    def __init__(self, stream: Reader, limit: int, deadline: float, expected: int | None = None) -> None:
        self.stream = stream
        self.remaining = limit
        self.deadline = deadline
        self.expected = expected
        if expected is not None and expected > limit:
            raise KnowledgeImportError(_SIZE_ERROR)

    def read(self, size: int = -1) -> bytes:
        if size == 0:
            return b""
        if time.monotonic() >= self.deadline:
            raise TimeoutError()
        amount = self.remaining + 1
        data = self.stream.read(min(amount, size) if size >= 0 else amount)
        self.remaining -= len(data)
        if self.remaining < 0:
            raise KnowledgeImportError(_SIZE_ERROR)
        if self.expected is not None:
            self.expected -= len(data)
            if self.expected < 0 or (not data and self.expected):
                raise IncompleteRead(b"")
        return data


def _delay(exc: Exception, attempt: int) -> float | None:
    if isinstance(exc, HTTPError):
        if exc.code not in {408, 429, 500, 502, 503, 504}:
            return None
        retry_after = exc.headers.get("Retry-After") if exc.headers else None
        if retry_after is not None:
            # Defer long or absolute retry times to a future scheduled sync.
            if not retry_after.isdecimal() or len(retry_after) > 2 or int(retry_after) > 5:
                return None
            return float(retry_after)
    else:
        reason = exc.reason if isinstance(exc, URLError) else exc
        if isinstance(reason, ssl.SSLError):
            return None
        if not isinstance(reason, (TimeoutError, ConnectionError, IncompleteRead, EOFError)) and (
            not isinstance(reason, OSError)
            or reason.errno not in {socket.EAI_AGAIN, errno.ENETUNREACH, errno.EHOSTUNREACH}
        ):
            return None
    return 0.5 * 2**attempt


def _consume(
    request: Request, parse: Callable[[Reader], _T], max_bytes: int, deadline: float, timeout: int,
) -> _T:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError()
    with build_opener(OfficialRedirects()).open(request, timeout=min(remaining, timeout)) as response:
        validate_url(response.geturl())
        if getattr(response, "status", 200) != 200:
            raise KnowledgeImportError("官方接口未返回完整响应")
        encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
        length = response.headers.get("Content-Length")
        if length is not None and (not length.isdecimal() or len(length) > 12):
            raise KnowledgeImportError("官方接口响应长度无效")
        wire_limit = min(max_bytes, 64 * 1024 * 1024) if encoding == "gzip" else max_bytes
        raw = _BoundedReader(response, wire_limit, deadline, int(length) if length else None)
        if encoding == "gzip":
            with gzip.GzipFile(fileobj=raw, mode="rb") as decoded:
                return parse(_BoundedReader(decoded, max_bytes, deadline))
        if encoding != "identity":
            raise KnowledgeImportError("官方接口压缩格式不支持")
        return parse(raw)


def read_stream(
    url: str, parse: Callable[[Reader], _T], max_bytes: int, timeout: int = 30, *, query: bytes | None = None,
) -> _T:
    validate_url(url)
    headers = {
        "User-Agent": "Linux-AIOps/1.0 vulnerability-intelligence",
        "Accept": "application/json, application/xml, text/plain, */*",
        "Accept-Encoding": "gzip",
    }
    if query is not None:
        if url != "https://www.openeuler.org/api-cve/cve-security-notice-server/securitynotice/findAll":
            raise KnowledgeImportError("仅允许 openEuler 公告列表查询")
        headers["Content-Type"] = "application/json;charset=UTF-8"
    deadline = time.monotonic() + 2 * timeout
    if (budget := _deadline.get()) is not None:
        deadline = min(deadline, budget)
    for attempt in range(3):
        try:
            return _consume(Request(url, data=query, headers=headers), parse, max_bytes, deadline, timeout)
        except (gzip.BadGzipFile, zlib.error) as exc:
            raise KnowledgeImportError("官方接口压缩数据无效") from exc
        except (OSError, IncompleteRead, EOFError) as exc:
            delay = _delay(exc, attempt)
            if isinstance(exc, HTTPError):
                exc.close()
            if attempt == 2 or delay is None or time.monotonic() + delay >= deadline:
                raise KnowledgeImportError("官方漏洞源暂时不可达") from exc
            time.sleep(delay)
    raise AssertionError("unreachable")


def _read_all(stream: Reader) -> bytes:
    return b"".join(iter(lambda: stream.read(65536), b""))


def read_bytes(url: str, max_bytes: int = 32 * 1024 * 1024, timeout: int = 30) -> bytes:
    return read_stream(url, _read_all, max_bytes, timeout)


def read_json(
    url: str, max_bytes: int = 32 * 1024 * 1024, timeout: int = 30, *, query: bytes | None = None,
) -> dict[str, object] | list[object]:
    try:
        value = json.loads(read_stream(url, _read_all, max_bytes, timeout, query=query))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise KnowledgeImportError("官方漏洞源返回无效 JSON") from exc
    if not isinstance(value, (dict, list)):
        raise KnowledgeImportError("官方漏洞源返回结构无效")
    return value
