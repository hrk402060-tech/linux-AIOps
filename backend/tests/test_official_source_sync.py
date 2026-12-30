from datetime import datetime, timedelta, timezone
from email.message import Message
from json import JSONDecodeError
import socket
import ssl
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from src.models.knowledge import KnowledgeSource
from src.services import anolis_sync, knowledge, knowledge_publish, official_http, official_source_sync, openeuler_sync
from test_knowledge_api import _import_package, _signing_material
from test_knowledge_multi_source import package


@pytest.mark.parametrize("source_name,family", [
    ("Ubuntu Security Notices", "ubuntu"),
    ("Debian Security Advisories", "debian"),
    ("Red Hat Security Advisories", "rhel"),
    ("Anolis Security Advisories", "anolis"),
    ("Upstream Service Advisories", "other"),
])
def test_registered_adapter_can_sync_through_existing_admin_api(
    client: TestClient, source_name: str, family: str,
) -> None:
    sources = client.get("/api/v1/knowledge/sources").json()
    source = next(item for item in sources if item["name"] == source_name)
    assert source["online_url"].startswith("https://")
    adapter = Mock(return_value=package(source_name, family, "CVE-2026-12345"))
    with patch.dict(official_source_sync.SOURCE_ADAPTERS, {source_name: adapter}):
        response = client.post(f"/api/v1/knowledge/sources/{source['id']}/sync")
    assert response.status_code == 200
    assert response.json()["source_name"] == source_name
    assert response.json()["status"] == "completed"
    assert client.get("/api/v1/knowledge/advisories").json()[0]["source_name"] == source_name


def test_official_failure_records_failure_and_preserves_previous_snapshot(client: TestClient) -> None:
    source = next(item for item in client.get("/api/v1/knowledge/sources").json()
                  if item["name"] == "Red Hat Security Advisories")
    adapter = Mock(return_value=package(source["name"], "rhel", "CVE-2026-12345"))
    with patch.dict(official_source_sync.SOURCE_ADAPTERS, {source["name"]: adapter}):
        assert client.post(f"/api/v1/knowledge/sources/{source['id']}/sync").status_code == 200
        before = client.get("/api/v1/knowledge/summary").json()
        adapter.side_effect = knowledge.KnowledgeImportError("官方接口暂时不可达")
        failed = client.post(f"/api/v1/knowledge/sources/{source['id']}/sync")
    assert failed.status_code == 422
    assert client.get("/api/v1/knowledge/summary").json() == before
    assert client.get("/api/v1/knowledge/sync-runs").json()[0]["status"] == "failed"
    coverage = client.get("/api/v1/knowledge/coverage").json()
    assert next(row for row in coverage["sources"] if row["source_id"] == source["id"])["health"] == "failed"


def test_anolis_denial_preserves_last_success_without_disclosing_vendor_response(client: TestClient) -> None:
    name = anolis_sync.SOURCE_NAME
    sources = "/api/v1/knowledge/sources"
    source = next(item for item in client.get(sources).json() if item["name"] == name)
    path = f"{sources}/{source['id']}/sync"
    adapter = Mock(return_value=package(name, "anolis", "CVE-2026-12345"))
    with patch.dict(official_source_sync.SOURCE_ADAPTERS, {name: adapter}):
        assert client.post(path).status_code == 200
    before = client.get("/api/v1/knowledge/summary").json()
    previous = next(item for item in client.get(sources).json() if item["name"] == name)
    assert previous["last_sync_at"]
    with patch.object(official_http, "build_opener") as opener:
        read = opener.return_value.open
        read.side_effect = HTTPError(anolis_sync.LIST_URL, 403, "private-error", Message(), None)
        failed = client.post(path)
    assert failed.status_code == 422 and read.call_count == 1
    message = failed.json()["detail"]
    assert "403" in message and "签名包" in message and "private-error" not in message
    run = client.get("/api/v1/knowledge/sync-runs").json()[0]
    assert run["status"] == "failed" and run["message"] == message
    assert next(item for item in client.get(sources).json() if item["name"] == name) == previous
    assert client.get("/api/v1/knowledge/summary").json() == before

    private_key, public_key = _signing_material()
    client.app.state.knowledge_trusted_keys = {"test-key": public_key}
    signed = package(name, "anolis", "CVE-2026-12346").model_dump_json().encode()
    assert _import_package(client, private_key, signed).status_code == 201
    runs = client.get("/api/v1/knowledge/sync-runs").json()
    assert runs[0]["source_name"] == name and runs[0]["mode"] == "offline_package"
    assert runs[0]["status"] == "completed" and runs[1]["status"] == "failed"


def test_source_rejection_is_distinct_from_bad_data_for_sync_and_backfill(client: TestClient) -> None:
    source = next(item for item in client.get("/api/v1/knowledge/sources").json()
                  if item["name"] == openeuler_sync.SOURCE_NAME)
    assert source["online_url"] == openeuler_sync.LIST_URL

    def reject(*args: object) -> None:
        assert official_http._deadline.get() is not None
        official_http.validate_url("https://unapproved.example/private-error")

    with patch.object(openeuler_sync, "fetch_package", side_effect=reject):
        failed = client.post(f"/api/v1/knowledge/sources/{source['id']}/sync")
    message = failed.json()["detail"]
    assert failed.status_code == 422 and "来源" in message and "private-error" not in message
    assert client.get("/api/v1/knowledge/sync-runs").json()[0]["message"] == message
    with patch("src.services.knowledge_backfill.fetch_page", side_effect=reject):
        path = "/api/v1/knowledge/backfills"
        assert client.post(path, json={"batch_size": 1, "delay_seconds": 0}).status_code == 202
    job = client.get(path).json()[0]
    assert job["status"] == "failed" and job["current_page"] == 1
    assert message in job["error_message"] and "可从当前页续跑" in job["error_message"]


def test_source_failure_reasons_are_safe_and_consistent(
    client: TestClient, caplog: pytest.LogCaptureFixture,
) -> None:
    name = "Ubuntu Security Notices"
    source = next(row for row in client.get("/api/v1/knowledge/sources").json() if row["name"] == name)
    private = "private-error-marker"
    cases = [
        (HTTPError("https://example.test", 403, private, Message(), None), "官方接口返回 HTTP 403"),
        (URLError(TimeoutError(private)), "官方接口连接超时"),
        (URLError(socket.gaierror(private)), "官方接口域名解析失败"),
        (URLError(ssl.SSLError(private)), "官方接口 TLS 连接失败"),
        (ConnectionRefusedError(private), "官方接口连接失败"),
        (JSONDecodeError(private, private, 0), "官方接口响应格式无效"),
        ("官方漏洞源响应超过大小限制", "官方接口响应超过大小限制"),
        ("openEuler 官方接口响应超过 8 MiB", "官方接口响应超过大小限制"),
        ("Red Hat 未返回含可验证 RHEL 修复包的官方公告", "官方数据未提供可验证的修复包"),
        (private, "官方数据未通过校验"),
    ]
    adapter = Mock()
    with patch.dict(official_source_sync.SOURCE_ADAPTERS, {name: adapter}):
        for reason, expected in cases:
            failure = knowledge.KnowledgeImportError(reason if isinstance(reason, str) else private)
            if isinstance(reason, Exception):
                failure.__cause__ = reason
            adapter.side_effect = failure
            response = client.post(f"/api/v1/knowledge/sources/{source['id']}/sync")
            assert response.status_code == 422
            runs = client.get("/api/v1/knowledge/sync-runs")
            assert private not in response.text + runs.text + caplog.text
            assert response.json()["detail"] == expected
            assert runs.json()[0]["message"] == expected
            assert runs.json()[0]["status"] == "failed"


def test_offline_source_cannot_be_enabled_as_unsigned_official_connector(client: TestClient) -> None:
    source = next(item for item in client.get("/api/v1/knowledge/sources").json()
                  if item["name"] == "CNVD")
    client.app.state.knowledge_connectors = {"CNVD": {"package_url": "https://example.test"}}
    with patch("src.services.knowledge_sync.sync_source") as connector:
        response = client.post(f"/api/v1/knowledge/sources/{source['id']}/sync")
    assert response.status_code == 409
    connector.assert_not_called()


def test_disabled_official_source_rejects_sync(client: TestClient) -> None:
    with client.app.state.session_factory() as session:
        source = session.scalar(select(KnowledgeSource).where(
            KnowledgeSource.name == "Red Hat Security Advisories",
        ))
        source.enabled = False
        session.commit()
        identity = source.id
    adapter = Mock()
    with patch.dict(official_source_sync.SOURCE_ADAPTERS, {"Red Hat Security Advisories": adapter}):
        assert client.post(f"/api/v1/knowledge/sources/{identity}/sync").status_code == 409
    adapter.assert_not_called()


def test_sync_mutex_rejects_duplicate_and_recovers_expired_run(client: TestClient) -> None:
    with client.app.state.session_factory() as session:
        source = session.scalar(select(KnowledgeSource).where(
            KnowledgeSource.name == "Red Hat Security Advisories",
        ))
        run = knowledge_publish.start_source_run(session, source, "official_https_api")
        with pytest.raises(knowledge.KnowledgeConflictError):
            knowledge_publish.start_source_run(session, source, "official_https_api")
        run.started_at = datetime.now(timezone.utc) - timedelta(hours=2)
        session.commit()
        new = knowledge_publish.start_source_run(session, source, "official_https_api")
        session.refresh(run)
        assert new.id != run.id
        assert run.status == "failed"
        assert run.finished_at is not None
        with pytest.raises(knowledge.KnowledgeConflictError):
            knowledge_publish.publish_source_package(
                session, source, package(source.name, "rhel", "CVE-2026-12345"),
                run, "official-https-adapter",
            )


@pytest.mark.parametrize("name", ["Ubuntu Security Notices", openeuler_sync.SOURCE_NAME])
@pytest.mark.parametrize("stage", ["fetch", "publish", "after_commit"])
def test_unexpected_source_failure_only_closes_its_own_running_record(
    client: TestClient, name: str, stage: str, caplog: pytest.LogCaptureFixture,
) -> None:
    source = next(row for row in client.get("/api/v1/knowledge/sources").json() if row["name"] == name)
    path = f"/api/v1/knowledge/sources/{source['id']}/sync"
    incoming = package(name, "ubuntu" if name.startswith("Ubuntu") else "openeuler", "CVE-2026-12345")
    adapter = Mock(return_value=incoming)
    original = knowledge_publish.publish_source_package

    def interrupted(*args: object, **kwargs: object) -> None:
        if stage == "after_commit":
            original(*args, **kwargs)
        raise OperationalError("sync-private-marker", {}, RuntimeError())

    if stage == "fetch":
        adapter.side_effect = RuntimeError("sync-private-marker")
    with patch.dict(official_source_sync.SOURCE_ADAPTERS, {"Ubuntu Security Notices": adapter}), \
            patch.object(openeuler_sync, "fetch_package", adapter):
        with patch.object(knowledge_publish, "publish_source_package", interrupted):
            result = client.post(path)
        runs = client.get("/api/v1/knowledge/sync-runs")
        assert "sync-private-marker" not in result.text + runs.text + caplog.text
        assert runs.json()[0]["status"] == ("completed" if stage == "after_commit" else "failed")
        assert runs.json()[0]["finished_at"]
        adapter.side_effect = None
        assert client.post(path).status_code == 200
    assert len(client.get("/api/v1/knowledge/releases").json()) == 1
