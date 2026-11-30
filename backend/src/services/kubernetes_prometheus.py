import ipaddress
import json
import math
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx

from src.services.kubernetes_cluster_transport import KubernetesConnectionError
from src.services.kubernetes_kubeconfig import validate_address
from src.services.kubernetes_overview_metrics import timestamp, unavailable_metrics
from src.services.kubernetes_overview_transport import CollectionBudget

WINDOW_SECONDS = 120
MAX_SAMPLE_AGE = 90
MAX_BYTES = 1024 * 1024
MAX_ROWS = 12000
_IDLE = 'node_cpu_seconds_total{job="node-exporter",mode="idle"}'
_TOTAL = 'node_memory_MemTotal_bytes{job="node-exporter"}'
_AVAILABLE = 'node_memory_MemAvailable_bytes{job="node-exporter"}'
_CPUS = f"count by (instance) ({_IDLE})"
_RATES = f"(rate({_IDLE}[{WINDOW_SECONDS}s]) and {_IDLE})"
_CPU_OK = (
    f"({_CPUS} == count by (instance) ({_RATES})) "
    f"unless on (instance) (count by (instance, cpu) ({_IDLE}) > 1)"
)
_SIGNALS = {
    "cpu_busy": f"({_CPUS} - sum by (instance) ({_RATES})) and on (instance) ({_CPU_OK})",
    "cpu_total": _CPUS,
    "memory_used": f"{_TOTAL} - {_AVAILABLE}",
    "memory_total": _TOTAL,
    "cpu_time": f"min by (instance) (timestamp({_IDLE}))",
    "memory_time": f"timestamp({_TOTAL}) == timestamp({_AVAILABLE})",
}
QUERY = " or ".join(
    f'label_replace(({expression}) and on (instance) (up{{job="node-exporter"}} == 1),'
    f' "signal", "{signal}", "instance", ".+")'
    for signal, expression in _SIGNALS.items()
)


def source_for(config: str, cluster_id: str, api_server: str) -> str | None:
    bindings = json.loads(config or "{}")
    if not isinstance(bindings, dict):
        raise ValueError("expected a Prometheus cluster binding map")
    if cluster_id not in bindings:
        return None
    binding = bindings[cluster_id]
    if not isinstance(binding, dict) or set(binding) != {"api_server", "url"}:
        raise ValueError("invalid Prometheus cluster binding")
    if binding["api_server"] != api_server:
        return None
    value = binding["url"]
    if not isinstance(value, str) or len(value) > 128 or any(ord(char) <= 32 for char in value):
        raise ValueError("invalid Prometheus URL")
    url = urlsplit(value)
    if (
        url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
        or url.password is not None or url.path not in {"", "/"} or "?" in value or "#" in value
        or url.port == 0
    ):
        raise ValueError("invalid Prometheus URL")
    host = validate_address(url.hostname)
    authority = f"[{host}]" if ":" in host else host
    port = f":{url.port}" if url.port is not None else ""
    return f"{url.scheme}://{authority}{port}"


def _request(endpoint: str, budget: CollectionBudget) -> list[object]:
    timeout = min(5.0, budget.remaining())
    deadline = time.monotonic() + timeout
    with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False) as client:
        with client.stream(
            "GET", f"{endpoint}/api/v1/query",
            params={"query": QUERY, "timeout": "4s"},
            headers={"Accept": "application/json", "Accept-Encoding": "identity"},
        ) as response:
            response.raise_for_status()
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise ValueError("unexpected Prometheus content encoding")
            body = bytearray()
            for chunk in response.iter_raw():
                budget.remaining()
                if time.monotonic() >= deadline or len(body) + len(chunk) > MAX_BYTES:
                    raise ValueError("Prometheus response exceeds budget")
                budget.charge(len(chunk))
                body.extend(chunk)
    budget.remaining()
    document = json.loads(body)
    data = document.get("data") if isinstance(document, dict) and document.get("status") == "success" else None
    rows = data.get("result") if isinstance(data, dict) and data.get("resultType") == "vector" else None
    if not isinstance(rows, list) or len(rows) > MAX_ROWS or document.get("warnings"):
        raise ValueError("invalid Prometheus vector")
    return rows


def _node_ips(node: dict[str, object]) -> set[str]:
    status = node.get("status")
    addresses = status.get("addresses") if isinstance(status, dict) else None
    if not isinstance(addresses, list):
        return set()
    ips: set[str] = set()
    for item in addresses:
        if not isinstance(item, dict) or item.get("type") != "InternalIP":
            continue
        try:
            ips.add(str(ipaddress.ip_address(item.get("address"))))
        except ValueError:
            continue
    return ips


def _instances(rows: list[object]) -> dict[str, dict[str, list[float]]]:
    result: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        labels = row.get("metric") if isinstance(row, dict) else None
        if not isinstance(labels, dict):
            continue
        instance, signal = labels.get("instance"), labels.get("signal")
        if not isinstance(instance, str) or not isinstance(signal, str) or signal not in _SIGNALS:
            continue
        value = row.get("value")
        try:
            number = float(value[1]) if isinstance(value, list) and len(value) == 2 else math.nan
        except (ValueError, TypeError, OverflowError):
            number = math.nan
        result[instance][signal].append(number)
    return result


def _by_ip(instances: dict[str, dict[str, list[float]]]) -> dict[str, list[dict[str, list[float]]]]:
    by_ip: dict[str, list[dict[str, list[float]]]] = defaultdict(list)
    for instance, signals in instances.items():
        host, separator, port = instance.rpartition(":")
        if not separator or not (port.isascii() and port.isdecimal() and 1 <= len(port) <= 5):
            continue
        try:
            address = ipaddress.ip_address(host.strip("[]"))
        except ValueError:
            continue
        if 0 < int(port) <= 65535:
            by_ip[str(address)].append(signals)
    return by_ip


def _sample(
    node: dict[str, object], signals: dict[str, list[float]], now: datetime,
) -> tuple[float, float, float, float, float] | None:
    if set(signals) != set(_SIGNALS) or any(
        len(values) != 1 or not math.isfinite(values[0]) for values in signals.values()
    ):
        return None
    cpu, cores, used, total, cpu_time, memory_time = (signals[key][0] for key in _SIGNALS)
    meta = node.get("metadata")
    try:
        created = timestamp(meta.get("creationTimestamp") if isinstance(meta, dict) else None).timestamp()
    except (ValueError, OverflowError, OSError):
        return None
    earliest, latest = min(cpu_time, memory_time), max(cpu_time, memory_time)
    evaluated = now.timestamp()
    if (
        not (1 <= cores <= 100000 and cores.is_integer() and -1e-6 <= cpu <= cores + 1e-6)
        or not (0 <= used <= total <= 1e18 and total > 0)
        or not (max(evaluated - MAX_SAMPLE_AGE, created + WINDOW_SECONDS) <= earliest <= latest <= evaluated + 5)
        or latest - earliest > 30
    ):
        return None
    return min(cores, max(cpu, 0)), cores, used, total, earliest


def _unavailable(total: int, code: str) -> dict[str, object]:
    return {
        **unavailable_metrics(total, code), "source": "prometheus",
        "match_basis": "current_node_internal_ip_and_sample_time",
    }


def summarize(nodes: list[dict[str, object]], rows: list[object], now: datetime) -> dict[str, object]:
    by_ip = _by_ip(_instances(rows))
    ips_by_node = [_node_ips(node) for node in nodes]
    counts = Counter(ip for ips in ips_by_node for ip in ips)
    samples = []
    for node, ips in zip(nodes, ips_by_node, strict=True):
        candidates = [signals for ip in ips for signals in by_ip.get(ip, [])]
        if len(candidates) == 1 and all(counts[ip] == 1 for ip in ips):
            sample = _sample(node, candidates[0], now)
            if sample is not None:
                samples.append(sample)
    result = _unavailable(len(nodes), "prometheus_no_valid_samples")
    if not samples:
        return result
    cpu, cores, used, total = (sum(sample[index] for sample in samples) for index in range(4))
    oldest = datetime.fromtimestamp(min(sample[4] for sample in samples), timezone.utc)
    return {
        **result, "state": "complete" if len(samples) == len(nodes) else "partial",
        "cpu_cores": cpu, "cpu_capacity_cores": cores, "cpu_percent": cpu / cores * 100,
        "memory_bytes": used, "memory_capacity_bytes": total, "memory_percent": used / total * 100,
        "covered_nodes": len(samples), "sample_time": oldest.isoformat(),
        "window": "2m", "error_code": None,
    }


def collect(endpoint: str, nodes: list[dict[str, object]], budget: CollectionBudget) -> dict[str, object]:
    try:
        rows = _request(endpoint, budget)
    except (httpx.HTTPError, KubernetesConnectionError, ValueError, RecursionError):
        return _unavailable(len(nodes), "prometheus_query_failed")
    return summarize(nodes, rows, datetime.now(timezone.utc))


def expire_metrics(
    metrics: object, now: datetime, collection_interval: int, freshness: str,
) -> object:
    if not isinstance(metrics, dict) or metrics.get("source") != "prometheus" or metrics.get("state") == "unavailable":
        return metrics
    try:
        sampled = timestamp(metrics.get("sample_time"))
        expires = sampled + timedelta(seconds=max(180, collection_interval + MAX_SAMPLE_AGE))
    except (ValueError, TypeError):
        sampled = expires = None
    if freshness == "fresh" and sampled and expires and sampled <= now + timedelta(seconds=5) and now < expires:
        return {**metrics, "expires_at": expires.isoformat()}
    return {**metrics, "expired": True, "cpu_percent": None, "memory_percent": None,
            "cpu_cores": None, "memory_bytes": None}
