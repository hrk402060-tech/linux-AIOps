import http.client
import ipaddress
import re
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore, Timer
from urllib.parse import urlsplit

_connections = BoundedSemaphore(4)
_queries = BoundedSemaphore(4)
_resolver = ThreadPoolExecutor(max_workers=4, thread_name_prefix="probe-resolver")
_label = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


class DnsUnavailable(ValueError):
    """The approved asset had no observable DNS response this time."""


def _lookup(host: str) -> set[str]:
    try:
        records = socket.getaddrinfo(host + ".", None, type=socket.SOCK_STREAM)
        return {str(ipaddress.ip_address(record[4][0])) for record in records}
    finally:
        _queries.release()


def _resolve(host: str) -> set[str]:
    if not _queries.acquire(blocking=False):
        raise DnsUnavailable("域名解析繁忙，请稍后重试")
    try:
        return _resolver.submit(_lookup, host).result(timeout=2)
    except (OSError, ValueError) as exc:
        raise DnsUnavailable("域名解析失败或超时") from exc


def _match(host: str, approved: set[str]) -> None:
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        parts = host.split(".")
        if (len(host) > 253 or len(parts) < 2 or not parts[-1][0:1].isalpha()
                or any(not _label.fullmatch(label) for label in parts)):
            raise ValueError("请输入有效的完整业务域名或资产 IP") from None
        if _resolve(host) != approved:
            raise ValueError("域名解析结果必须与批准地址集合完全一致")
    else:
        if {str(literal)} != approved:
            raise ValueError("Destination must match the selected linked asset IP")


class BudgetHTTPSConnection(http.client.HTTPSConnection):
    def connect(self) -> None:
        started = time.monotonic()
        http.client.HTTPConnection.connect(self)
        remaining = float(self.timeout) - (time.monotonic() - started)
        if remaining <= 0:
            raise TimeoutError
        self.sock.settimeout(remaining)
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.host)


def approved_networks(cidrs: str) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    try:
        return [ipaddress.ip_network(value.strip()) for value in cidrs.split(",") if value.strip()]
    except ValueError as exc:
        raise ValueError("Invalid server probe allowlist") from exc


def _platform_addresses() -> set[str]:
    addresses: set[str] = set()
    for host in (socket.gethostname(), "backend", "frontend", "postgres"):
        try:
            addresses.update(row[4][0] for row in socket.getaddrinfo(host, None))
        except socket.gaierror:
            continue  # Compose aliases are absent outside the deployment network.
    return addresses


def validate_url(url: str, asset_host: str, allowed_cidrs: str = "") -> str:
    return validate_targets(url, [asset_host], allowed_cidrs)[0]


def validate_targets(url: str, hosts: list[str], allowed_cidrs: str) -> list[str]:
    try:
        parsed = urlsplit(url)
        port = parsed.port
        addresses = [ipaddress.ip_address(host) for host in hosts]
    except ValueError as exc:
        raise ValueError("拨测须绑定有效的资产 IP 和端口") from exc
    if not 1 <= len(addresses) <= 4 or len(set(addresses)) != len(hosts):
        raise ValueError("批准地址需互不重复且最多 4 个")
    if parsed.scheme not in {"http", "https"} or parsed.username is not None or parsed.password is not None:
        raise ValueError("Only HTTP(S) URLs without credentials are allowed")
    if (not parsed.hostname or parsed.netloc.endswith(":") or "%" in parsed.netloc or any("%" in h for h in hosts)
            or any(char in url for char in "?#\\") or not url.isascii() or not url.isprintable() or " " in url):
        raise ValueError("URL 须使用标准地址和路径，不允许查询参数、锚点或空白")
    networks = approved_networks(allowed_cidrs)
    if any(not any(a in network for network in networks) for a in addresses):
        raise ValueError("Destination is not in the server-approved probe allowlist")
    canonical = [str(a) for a in addresses]
    if set(canonical) & _platform_addresses():
        raise ValueError("Platform management destinations are forbidden")
    if any(a.is_loopback or a.is_link_local or a.is_multicast or a.is_unspecified for a in addresses):
        raise ValueError("Loopback, metadata, link-local and multicast destinations are forbidden")
    if any(a.version == 6 and a.ipv4_mapped is not None for a in addresses):
        raise ValueError("IPv4-mapped IPv6 destinations are forbidden")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Invalid destination port")
    _match(parsed.hostname, set(canonical))
    return canonical


def check_http(url: str, method: str, expected_status: int, timeout: int, address: str | None = None) -> dict[str, object]:
    if not _connections.acquire(blocking=False):
        raise ValueError("Probe concurrency limit reached; retry later")
    try:
        return _check_http(url, method, expected_status, timeout, address)
    finally:
        _connections.release()


def _expire_connection(connection: http.client.HTTPConnection) -> None:
    sock = connection.sock
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            return  # A concurrent normal close already ended the connection.


def _check_http(url: str, method: str, expected_status: int, timeout: int, address: str | None) -> dict[str, object]:
    parsed = urlsplit(url)
    started = time.monotonic()
    connection: http.client.HTTPConnection | None = None
    deadline: Timer | None = None
    try:
        host = parsed.hostname or ""
        pinned = str(ipaddress.ip_address(address or host))
        if parsed.scheme == "https":
            connection = BudgetHTTPSConnection(host, port=parsed.port, timeout=timeout, context=ssl.create_default_context())
        else:
            connection = http.client.HTTPConnection(host, port=parsed.port, timeout=timeout)
        if address:
            # Keep the URL authority for Host and TLS; never resolve it again at connect time.
            connection._create_connection = lambda pair, *args: socket.create_connection((pinned, pair[1]), *args)
        connection.connect()
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            raise TimeoutError
        deadline = Timer(remaining, _expire_connection, args=(connection,))
        deadline.daemon = True
        deadline.start()
        connection.request(method, parsed.path or "/", headers={"User-Agent": "Sentinel-ReadOnly-Probe/1.0", "Connection": "close"})
        response = connection.getresponse()
        matches = response.status == expected_status
        return {"status": "healthy" if matches else "unhealthy", "http_status": response.status, "latency_ms": int((time.monotonic() - started) * 1000), "error_code": None if matches else "http_status_mismatch"}
    except (socket.timeout, TimeoutError):
        code = "timeout"
    except ssl.SSLError:
        code = "tls_error"
    except (OSError, http.client.HTTPException):
        code = "timeout" if time.monotonic() - started >= timeout else "connection_error"
    finally:
        if deadline is not None:
            deadline.cancel()
        if connection is not None:
            connection.close()
    return {"status": "error", "http_status": None, "latency_ms": int((time.monotonic() - started) * 1000), "error_code": code}
