from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from io import BytesIO
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfReader
import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from src.models.report import ScanReport
from src.models.scan_task import ScanStatus, ScanTask, ScanType
from src.services import reports


def _completed_scan(client: TestClient) -> str:
    task_id = str(uuid4())
    with client.app.state.session_factory() as session:
        session.add(ScanTask(
            id=task_id, name="生产环境漏洞扫描", scan_type=ScanType.COMPREHENSIVE,
            status=ScanStatus.COMPLETED, progress=100, read_only=True,
            asset_ids=["asset-1"], asset_snapshot=[{
                "id": "asset-1", "name": "web-01", "host": "10.0.0.8",
                "os_family": "openeuler", "environment": "production",
            }], knowledge_version="openeuler-test", findings=[{
                "asset_id": "asset-1", "asset_name": "web-01", "cve_id": "CVE-2026-1001",
                "title": "测试漏洞", "severity": "high", "package_name": "openssl",
                "installed_version": "1.0", "fixed_version": "1.1",
                "source_name": "openEuler Security Advisories",
                "advisory_id": "openEuler-SA-2026-1", "conclusion": "confirmed",
                "confidence": "high", "evidence_chain": [],
            }], result_summary={
                "assets_total": 1, "assets_scanned": 1, "assets_failed": 0,
                "critical": 0, "high": 1, "medium": 0, "low": 0,
                "manual_confirmation": 0,
            }, report_content="scan report", finished_at=datetime.now(timezone.utc),
        ))
        session.commit()
    return task_id


def test_generates_pdf_and_word_reports_with_audit(client: TestClient) -> None:
    scan_id = _completed_scan(client)
    pdf = client.post("/api/v1/reports", json={
        "scan_task_id": scan_id, "format": "pdf", "operator": "admin",
    })
    word = client.post("/api/v1/reports", json={
        "scan_task_id": scan_id, "format": "docx", "operator": "admin",
    })

    assert pdf.status_code == 201
    assert word.status_code == 201
    assert pdf.json()["status"] == "completed"
    assert pdf.json()["sha256"]
    listing = client.get("/api/v1/reports").json()
    assert len(listing) == 2
    assert listing[0]["knowledge_version"] == "openeuler-test"

    pdf_file = client.get(f"/api/v1/reports/{pdf.json()['id']}/download")
    docx_file = client.get(f"/api/v1/reports/{word.json()['id']}/download")
    assert pdf_file.headers.get("Cache-Control") == "no-store"
    assert docx_file.headers.get("Cache-Control") == "no-store"
    pdf_reader = PdfReader(BytesIO(pdf_file.content))
    assert len(pdf_reader.pages) >= 1
    assert "证据链" in "".join(page.extract_text() or "" for page in pdf_reader.pages)
    document = Document(BytesIO(docx_file.content))
    assert document.paragraphs[0].text == "Linux 漏洞扫描报告"
    assert "证据链" in [paragraph.text for paragraph in document.paragraphs]
    detail = client.get(f"/api/v1/reports/{pdf.json()['id']}").json()
    assert detail["download_count"] == 1
    assert detail["audit_history"][-1]["action"] == "downloaded"


def test_report_list_never_fetches_binary_documents(client: TestClient, database_session: Session) -> None:
    response = client.post("/api/v1/reports", json={
        "scan_task_id": _completed_scan(client), "format": "docx",
    })
    statements: list[str] = []
    engine = database_session.get_bind()

    def capture(_conn: object, _cursor: object, statement: str, *_: object) -> None:
        if "scan_reports" in statement:
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        listing = client.get("/api/v1/reports")
        preview = client.get(f"/api/v1/reports/{response.json()['id']}")
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert listing.json() == [response.json()]
    assert preview.json() == response.json()
    assert len(statements) == 2
    assert all("file_content" not in statement for statement in statements)


def test_report_requires_completed_scan_and_supports_retry(client: TestClient) -> None:
    asset = client.post("/api/v1/assets", json={
        "name": "queued-asset", "host": "10.0.0.9", "ssh_port": 22,
        "os_family": "openeuler", "environment": "test", "labels": [],
    }).json()
    queued = client.post("/api/v1/scan-tasks", json={
        "name": "未完成扫描", "scan_type": "host_vulnerability",
        "asset_ids": [asset["id"]],
    }).json()
    rejected = client.post("/api/v1/reports", json={
        "scan_task_id": queued["id"], "format": "pdf", "operator": "admin",
    })
    assert rejected.status_code == 409

    scan_id = _completed_scan(client)
    created = client.post("/api/v1/reports", json={
        "scan_task_id": scan_id, "format": "pdf", "operator": "admin",
    }).json()
    with client.app.state.session_factory() as session:
        report = session.get(ScanReport, created["id"])
        assert report is not None
        report.status = "failed"
        report.file_content = None
        report.error_message = "temporary failure"
        session.commit()
    retried = client.post(f"/api/v1/reports/{created['id']}/retry", json={
        "operator": "admin",
    })
    assert retried.status_code == 200
    assert retried.json()["status"] == "completed"


def _failed_report(client: TestClient) -> str:
    with patch.object(reports.report_documents, "build_document", side_effect=ValueError("failure")):
        response = client.post("/api/v1/reports", json={
            "scan_task_id": _completed_scan(client), "format": "pdf",
        })
    assert response.status_code == 201
    assert response.json()["status"] == "failed"
    return response.json()["id"]


@pytest.mark.parametrize("fail", [True, False])
def test_concurrent_retries_only_build_once(client: TestClient, fail: bool) -> None:
    report_id = _failed_report(client)
    url = f"/api/v1/reports/{report_id}/retry"
    barrier = Barrier(2, timeout=8)
    original = reports.generate_report

    def simultaneous(session: Session, report: ScanReport, operator: str) -> ScanReport:
        assert report.status == "failed"
        barrier.wait()
        return original(session, report, operator)

    with patch.object(reports, "generate_report", side_effect=simultaneous), patch.object(
        reports.report_documents, "build_document", return_value=b"document",
        side_effect=ValueError("retry failed") if fail else None,
    ) as build, ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(client.post, url, json={}) for _ in range(2)]
        responses = [request.result(timeout=15) for request in requests]
    assert sorted(response.status_code for response in responses) == [200, 409]
    build.assert_called_once()
    result = next(response.json() for response in responses if response.status_code == 200)
    assert result["status"] == ("failed" if fail else "completed")
    assert len(result["audit_history"]) == 3
    if fail:
        assert client.post(url, json={}).json()["status"] == "completed"


def test_stale_retry_cannot_reclaim_a_new_failure(client: TestClient, database_session: Session) -> None:
    report_id = _failed_report(client)
    stale = database_session.get(ScanReport, report_id)
    assert stale is not None
    with patch.object(reports.report_documents, "build_document", side_effect=ValueError("again")) as build:
        response = client.post(f"/api/v1/reports/{report_id}/retry", json={})
        assert response.status_code == 200
        assert response.json()["status"] == "failed"
        with pytest.raises(reports.ReportConflictError):
            reports.generate_report(database_session, stale, "stale")
    build.assert_called_once()


def test_interrupted_generation_does_not_strand_report(client: TestClient) -> None:
    report_id = _failed_report(client)
    with client.app.state.session_factory() as session:
        report = session.get(ScanReport, report_id)
        assert report is not None
        with patch.object(reports.report_documents, "build_document", side_effect=SystemExit):
            with pytest.raises(SystemExit):
                reports.generate_report(session, report, "operator")
    detail = client.get(f"/api/v1/reports/{report_id}").json()
    assert detail["status"] == "failed"
    assert len(detail["audit_history"]) == 2
    retry = client.post(f"/api/v1/reports/{report_id}/retry", json={})
    assert retry.json()["status"] == "completed"


def test_concurrent_downloads_record_each_operator_once(client: TestClient) -> None:
    created = client.post("/api/v1/reports", json={
        "scan_task_id": _completed_scan(client), "format": "docx",
    })
    report_id = created.json()["id"]
    barrier = Barrier(2, timeout=8)

    def download(operator: str) -> bytes:
        with client.app.state.session_factory() as session:
            report = session.get(ScanReport, report_id)
            assert report is not None and report.download_count == 0
            barrier.wait()
            return reports.record_download(session, report, operator)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(download, ("alice", "bob"), timeout=15)
    assert first == second and len(first) > 0
    detail = client.get(f"/api/v1/reports/{report_id}").json()
    assert detail["download_count"] == 2
    assert sorted(entry["operator"] for entry in detail["audit_history"]
                  if entry["action"] == "downloaded") == ["alice", "bob"]
