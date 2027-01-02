from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from src.services import helm_native_catalog as catalog
from src.services.kubernetes_delivery_types import Blocked
from test_kubernetes_helm_native import Lab
from test_kubernetes_operations import APPROVE

pytest_plugins = ("test_kubernetes_clusters_api",)


@pytest.fixture
def lab(kclient: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lab:
    return Lab(kclient, tmp_path, monkeypatch)


def test_pinned_repository_with_no_browser_url(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    version = lab.target["versions"][0]
    version.pop("file")
    version["url"] = "https://repo.invalid/charts/portal-1.0.0.tgz"
    lab.save()
    requests: list[str] = []

    def fetch(url: str) -> bytes:
        requests.append(url)
        return b"1.0.0"

    monkeypatch.setattr(catalog, "download", fetch)
    result = lab.client.get(lab.url)
    assert result.json()["items"][0]["versions"][0]["source"] == "repository"
    assert "repo.invalid" not in result.text
    path = lab.approve()
    monkeypatch.setattr(catalog, "download", lambda url: b"tampered")
    lab.post(path + "/execute", {"confirmation": "payments/portal"}, 409)
    assert requests == [version["url"], version["url"]] and not lab.stub.writes


def test_reject_repository_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    class Redirect:
        status = 302

        def __init__(self, host: str, port: int, timeout: float) -> None:
            assert host == "repo.invalid" and port == 443 and 0 < timeout <= 15

        def request(self, method: str, path: str, **kwargs: Any) -> None:
            assert method == "GET" and path == "/portal.tgz"

        def getresponse(self) -> "Redirect":
            return self

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(catalog.http.client, "HTTPSConnection", Redirect)
    with pytest.raises(Blocked):
        catalog.download("https://repo.invalid/portal.tgz")


def test_missing_write_flag_allows_preview_only(lab: Lab) -> None:
    lab.target.pop("writable")
    lab.save()
    preview = lab.post("/preview", lab.payload)
    lab.post("/requests", {**lab.payload, "preview": preview["digest"], "request_id": str(uuid4()),
                           "reason": "本次申请禁止执行"}, 409)
    assert not lab.stub.writes


def test_generic_api_cannot_reconcile_native_order(lab: Lab) -> None:
    path = lab.approve()
    item = lab.generic + "/" + path.split("/")[-1]
    for action in ("review", "execute", "reconcile"):
        response = lab.client.post(f"{item}/{action}", json=APPROVE if action == "review" else {})
        assert response.status_code == 404
    assert not lab.stub.writes


def test_prior_release_not_managed_by_platform(lab: Lab) -> None:
    lab.stub.history.append(dict(chart="portal-1.0.0", revision=1, status="deployed", description="private-blue"))
    lab.stub.manifests.append(b"untrusted")
    assert "private-blue" not in lab.client.get(lab.url + "/portal").text
    lab.post("/preview", dict(mode="uninstall", target="portal", expected_revision=lab.payload["expected_revision"]), 409)
    assert not lab.stub.writes


def test_changed_values_cannot_reuse_preview(lab: Lab) -> None:
    preview = lab.post("/preview", lab.payload)
    lab.post("/requests", {**lab.payload, "values": lab.payload["values"] + "\nflag: true",
                           "preview": preview["digest"], "request_id": str(uuid4()), "reason": "测试参数绑定"}, 409)
    assert not lab.stub.writes


def test_only_exact_matching_native_review_can_start(lab: Lab) -> None:
    path = lab.approve()
    lab.target["writable"] = False
    lab.save()
    item = lab.client.get(lab.url + "/requests").json()["items"][0]
    assert not item["can_execute"]
    lab.post(path + "/execute", {"confirmation": "payments/portal"}, 409)


def test_release_history_is_read_only_after_revoke(lab: Lab) -> None:
    path = lab.approve()
    lab.stub.drop = True
    assert lab.post(path + "/execute", {"confirmation": "payments/portal"})["status"] == "unknown"
    lab.target["writable"] = False
    lab.save()
    assert lab.post(path + "/reconcile", {})["status"] == "succeeded"
    assert lab.stub.writes == ["install"]
