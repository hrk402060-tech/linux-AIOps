from datetime import datetime, timedelta, timezone
import json

import httpx
import pytest

from src.services import kubernetes_overview_collect as collector
from src.services import kubernetes_prometheus as prometheus
from src.services.kubernetes_cluster_transport import KubernetesConnectionError
from src.services.kubernetes_overview_transport import CollectionBudget

NOW = datetime(2026, 11, 30, 2, tzinfo=timezone.utc)
ENDPOINT = "https://192.0.2.1:6443"
PROMETHEUS = "http://192.0.2.1:30090"
INSTANCE = "192.0.2.1:9100"


def node(ip: str = "192.0.2.1") -> dict[str, object]:
    return {
        "metadata": {"uid": ip, "name": ip, "creationTimestamp": "2026-11-01T00:00:00Z"},
        "status": {"addresses": [{"type": "InternalIP", "address": ip}]},
    }


def vector(**overrides: float) -> list[dict[str, object]]:
    sampled = (NOW - timedelta(seconds=20)).timestamp()
    values = {"cpu_busy": 1, "cpu_total": 4, "memory_used": 1024, "memory_total": 4096,
              "cpu_time": sampled, "memory_time": sampled}
    return [
        {"metric": {"instance": INSTANCE, "signal": signal}, "value": [NOW.timestamp(), str(value)]}
        for signal, value in (values | overrides).items()
    ]


def test_binding_requires_matching_cluster_and_api_endpoint() -> None:
    config = json.dumps({"one": {"api_server": ENDPOINT, "url": PROMETHEUS}})
    assert prometheus.source_for(config, "one", ENDPOINT) == PROMETHEUS
    assert prometheus.source_for(config, "two", ENDPOINT) is None
    assert prometheus.source_for(config, "one", ENDPOINT.replace("6443", "8443")) is None


@pytest.mark.parametrize("url", [
    "http://dns.example", "http://127.0.0.1", "http://169.254.169.254",
    "http://192.0.2.1/api/v1/write", "http://user:pass@192.0.2.1", "http://192.0.2.1/?x=1",
])
def test_binding_rejects_ambiguous_or_nonapproved_targets(url: str) -> None:
    config = json.dumps({"one": {"api_server": ENDPOINT, "url": url}})
    with pytest.raises(ValueError):
        prometheus.source_for(config, "one", ENDPOINT)


def test_aggregates_only_matched_nodes_and_uses_real_sample_time() -> None:
    result = prometheus.summarize([node(), node("192.0.2.2")], vector(), NOW)
    assert result["state"] == "partial"
    assert result["covered_nodes"] == 1 and result["total_nodes"] == 2
    assert result["cpu_percent"] == result["memory_percent"] == 25
    assert result["cpu_capacity_cores"] == 4 and result["memory_capacity_bytes"] == 4096
    assert result["cpu_allocatable_cores"] is None and result["memory_allocatable_bytes"] is None
    assert result["sample_time"] == (NOW - timedelta(seconds=20)).isoformat()


@pytest.mark.parametrize("overrides", [
    {"cpu_time": (NOW - timedelta(minutes=4)).timestamp()},
    {"memory_time": (NOW + timedelta(minutes=1)).timestamp()},
    {"memory_time": (NOW - timedelta(seconds=100)).timestamp()},
    {"cpu_busy": float("nan")}, {"memory_used": 4097}, {"cpu_total": 0},
])
def test_invalid_or_stale_input_is_not_reported_as_zero(overrides: dict[str, float]) -> None:
    result = prometheus.summarize([node()], vector(**overrides), NOW)
    assert result["state"] == "unavailable" and result["cpu_percent"] is None


def test_rejects_duplicate_or_unmatched_node_data() -> None:
    records = vector()
    assert prometheus.summarize([node()], records + records, NOW)["covered_nodes"] == 0
    assert prometheus.summarize([node("192.0.2.2")], records, NOW)["covered_nodes"] == 0
    assert prometheus.summarize([node(), node()], records, NOW)["covered_nodes"] == 0
    assert prometheus.summarize([node()], records[:-1], NOW)["covered_nodes"] == 0


def test_expired_metrics_remain_historical_even_when_inventory_is_fresh() -> None:
    sample = prometheus.summarize([node()], vector(), NOW)
    current = prometheus.expire_metrics(sample, NOW + timedelta(seconds=300), 300, "fresh")
    assert current["cpu_percent"] == sample["cpu_percent"] and current["expires_at"]
    expired = prometheus.expire_metrics(sample, NOW + timedelta(seconds=391), 300, "fresh")
    assert expired["expired"] and expired["sample_time"] == sample["sample_time"]
    assert expired["cpu_percent"] is None and expired["memory_percent"] is None
    assert prometheus.expire_metrics(sample, NOW, 300, "stale")["cpu_percent"] is None


def test_queries_only_fixed_get_without_redirects_or_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[httpx.Request] = []
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(302, headers={"Location": "http://192.0.2.2"})
    client = httpx.Client
    monkeypatch.setattr(prometheus.httpx, "Client", lambda **kw: client(
        transport=httpx.MockTransport(handler), **kw,
    ))
    result = prometheus.collect(PROMETHEUS, [node()], CollectionBudget())
    assert result["error_code"] == "prometheus_query_failed"
    assert len(calls) == 1 and calls[0].method == "GET"
    assert calls[0].url.path == "/api/v1/query"
    assert "authorization" not in calls[0].headers and "cookie" not in calls[0].headers


def test_fallback_keeps_original_preflight_collection_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(collector, "read_kind", lambda _parsed, kind, _budget:
                        collector.KindResult("complete", [node()] if kind == "nodes" else [], None))
    def missing(*_args: object) -> dict[str, object]:
        raise KubernetesConnectionError("api_unavailable", "Missing Metrics API")
    monkeypatch.setattr(collector, "request_node_metrics", missing)
    monkeypatch.setattr(prometheus, "collect", lambda _url, nodes, _budget: prometheus.summarize(nodes, vector(), NOW))
    projection, state = collector.collect_overview(None, None, PROMETHEUS)
    assert projection["metrics"]["state"] == "complete"
    assert projection["metrics"]["source"] == "prometheus"
    assert projection["metrics"]["native_error_code"] == "api_unavailable"
    assert projection["metrics"]["error_code"] is None
    assert "Missing Metrics API" not in str(projection)
    assert projection["counts"]["nodes"] == 1 and state == "partial"


@pytest.mark.parametrize(("code", "safe_code"), [
    ("upstream_forbidden", "upstream_forbidden"), ("private-response", "collection_failed"),
])
def test_fallback_records_two_independent_sanitized_failures(
    monkeypatch: pytest.MonkeyPatch, code: str, safe_code: str,
) -> None:
    monkeypatch.setattr(collector, "read_kind", lambda _parsed, kind, _budget:
                        collector.KindResult("complete", [node()] if kind == "nodes" else [], None))

    def missing(*_args: object) -> dict[str, object]:
        raise KubernetesConnectionError(code, "private-response")

    monkeypatch.setattr(collector, "request_node_metrics", missing)
    monkeypatch.setattr(prometheus, "collect", lambda _url, nodes, _budget: prometheus.summarize(nodes, [], NOW))
    projection, state = collector.collect_overview(None, None, PROMETHEUS)
    assert state == "partial"
    assert projection["metrics"]["native_error_code"] == safe_code
    assert projection["metrics"]["error_code"] == "prometheus_no_valid_samples"
    assert "private-response" not in str(projection)
