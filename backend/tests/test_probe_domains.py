import socket
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from src.services import probe_http, probes
from test_probes_api import create_payload, seed_target

IP = "192.0.2.40"
HOST = "health.example.test"
URL = "https://health.example.test:8443/ready"


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(probe_http, "_platform_addresses", lambda: set())
    monkeypatch.setattr(socket, "getaddrinfo", Mock(side_effect=AssertionError("unexpected DNS request")))


def test_dns_rechecked_before_manual_runs(
    client: TestClient, database_session: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    client.app.state.runtime_settings.probe_allowed_cidrs = IP + "/32"
    answers = Mock(side_effect=[{IP}, {IP, "192.0.2.41"}, {IP}])
    monkeypatch.setattr(probe_http, "_resolve", answers)
    transport = Mock(return_value=dict(status="healthy", http_status=200, latency_ms=1, error_code=None))
    monkeypatch.setattr(probes, "check_http", transport)
    service, asset = seed_target(database_session)
    response = client.post("/api/v1/probes", json=create_payload(service, asset, url=URL))
    assert response.status_code == 201
    path = "/api/v1/probes/" + response.json()["id"]
    assert client.post(path + "/run").status_code == 400
    transport.assert_not_called()
    result = client.post(path + "/run")
    assert result.status_code == 201
    transport.assert_called_once_with(URL, "GET", 200, 5, IP)
    assert result.json()["config_snapshot"]["address"] == IP
    assert answers.call_count == 3


def test_https_connects_only_to_pinned_address_with_domain_sni(monkeypatch: pytest.MonkeyPatch) -> None:
    context = Mock()
    context.wrap_socket.return_value.getpeercert.return_value = {}
    monkeypatch.setattr(probe_http.ssl, "create_default_context", lambda: context)
    sender = Mock()
    monkeypatch.setattr(probe_http.http.client.HTTPConnection, "send", lambda connection, data: sender(data))
    monkeypatch.setattr(probe_http.BudgetHTTPSConnection, "getresponse", lambda self: Mock(status=302))
    connect = Mock()
    monkeypatch.setattr(socket, "create_connection", connect)
    result = probe_http.check_http(URL, "GET", 200, 3, IP)
    assert result["http_status"] == 302
    assert connect.call_count == 1 and connect.call_args.args[0] == (IP, 8443)
    assert context.wrap_socket.call_args.kwargs["server_hostname"] == HOST
    assert b"Host: health.example.test:8443\r\n" in sender.call_args.args[0]


@pytest.mark.parametrize("bad", [
    "http://localhost/", "http://bad-_label.test/", "http://0x7f000001/", "http://127.1/",
    "http://foo.test./", "http://☀.example/", "http://[fe80::1%25eth0]/", "https://foo.bar:/",
    URL + "#", URL + "?x=", URL + "\r", "http://foo.test/路径", "https://u@foo.bar/health",
])
def test_ambiguous_urls_rejected_before_dns(bad: str) -> None:
    with pytest.raises(ValueError):
        probe_http.validate_url(bad, IP, IP + "/32")


def test_unapproved_asset_never_resolves_hostname() -> None:
    with pytest.raises(ValueError):
        probe_http.validate_url(URL, IP, "192.0.2.41/32")


def test_dns_failure_does_not_expose_resolver_detail(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", Mock(side_effect=socket.gaierror("internal DNS detail")))
    with pytest.raises(ValueError, match="域名") as exc:
        probe_http.validate_url(URL, IP, IP + "/32")
    assert "internal" not in str(exc.value)
