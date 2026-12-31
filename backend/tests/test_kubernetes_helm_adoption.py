"""Read-only enrollment and the first independently approved patch."""
import copy
import json
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from src.models.kubernetes_operation import KubernetesHelmRevision
from src.services import kubernetes_delivery as delivery, kubernetes_delivery_flux as flux
from src.services.kubernetes_delivery_types import MARKER
from test_kubernetes_helm_lifecycle import Fixture, Flux, NS, REPOS, UID, create_lab as create_lab

pytest_plugins = ("test_kubernetes_clusters_api",)
NAMESPACE = str(uuid4())


class Existing(Flux):
    def __init__(self, install: dict[str, Any], marker: str | None) -> None:
        super().__init__()
        self.reads: list[str] = []
        self.ns = {"kind": "Namespace", "apiVersion": "v1",
                   "metadata": {"name": NS, "uid": NAMESPACE}, "status": {"phase": "Active"}}
        for repo in self.repos.values():
            repo.update(kind="OCIRepository", apiVersion="source.toolkit.fluxcd.io/v1")
        self.row = flux.document(flux.HelmPlan.model_validate(install), str(uuid4()))
        self.row["metadata"].update(uid=UID, generation=8, resourceVersion="23")
        self.row["metadata"]["annotations"] = {"existing": "keep"}
        if marker:
            self.row["metadata"]["annotations"][MARKER] = marker
        self.ready(0, 12)

    def get(self, path: str) -> dict[str, Any] | None:
        self.reads.append(path)
        if path == f"/api/v1/namespaces/{NS}":
            return copy.deepcopy(self.ns)
        return super().get(path)

    def create(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        raise AssertionError("No creation allowed")

    def patch(self, path: str, body: list[dict[str, Any]]) -> dict[str, Any]:
        assert self.row
        meta = self.row["metadata"]
        assert path.endswith("/payments/helmreleases/portal")
        for edit in body:
            parts = [name.replace("~1", "/") for name in edit["path"].removeprefix("/").split("/")]
            parent = self.row
            for part in parts[:-1]:
                parent = parent[part]
            if edit["op"] == "test":
                assert parent[parts[-1]] == edit["value"]
            else:
                assert edit["op"] in ("replace", "add")
                if edit["op"] == "add":
                    assert parts[-1] not in parent
                parent[parts[-1]] = edit["value"]
        meta["generation"] += 1
        meta["resourceVersion"] += "1"
        self.writes.append("patch")
        return copy.deepcopy(self.row)


def configure(lab: Fixture, monkeypatch: pytest.MonkeyPatch, marker: str | None = None) -> Existing:
    provider = Existing(lab.plan, marker)
    lab.remote = provider
    reader = lab.file.parent / "reader"
    reader.mkdir()
    for path in ("ca.crt", "token"):
        (reader / path).write_bytes(b"isolated-only")
    assert provider.row
    plan = {**lab.plan, "id": "adopt", "action": "helm_adopt", "identity": "reader",
            "management_identity": "delivery", "namespace_uid": NAMESPACE, "release_uid": UID,
            "generation": 8, "revision": 12, "marker": marker, "repository_generation": 1,
            "spec_digest": "sha256:" + flux.spec_digest(provider.row["spec"]),
            "repository_spec_digest": "sha256:" + flux.spec_digest(provider.repos["version-1"]["spec"])}
    lab.file.with_name("helm-adoptions.json").write_text(json.dumps([plan]), encoding="utf-8")
    lab.payload["profile_id"] = "adopt"

    def transport(item: Any, *args: object, check: bool, **kwargs: object) -> Existing:
        if item.action == "helm_adopt":
            assert check, "The adoption transport must be read-only"
        return provider

    monkeypatch.setattr(delivery, "DeliveryClient", transport)
    return provider


def baseline(lab: Fixture) -> str:
    profiles = lab.client.get(lab.url + "/profiles").json()["items"]
    option, = [row for row in profiles if row["action"] == "helm_adopt"]
    assert option["available"] and "只读" in option["summary"] and UID in option["summary"]
    item = lab.approved()
    response = lab.client.post(item + "/execute", json={})
    assert response.json()["status"] == "succeeded", response.text
    assert not lab.remote.writes
    assert not next(row["available"] for row in lab.client.get(lab.url + "/profiles").json()["items"]
                    if row["action"] == "helm_adopt")
    assert lab.client.post(item + "/execute", json={}).status_code == 409
    return item


@pytest.mark.parametrize("annotations", ["missing", "present", "marker"])
def test_readonly_baseline_then_approved_upgrade_and_rollback(
    lab: Fixture, monkeypatch: pytest.MonkeyPatch, annotations: str,
) -> None:
    provider = configure(lab, monkeypatch, str(uuid4()) if annotations == "marker" else None)
    assert provider.row
    if annotations == "missing":
        del provider.row["metadata"]["annotations"]
    before = copy.deepcopy(provider.row)
    item = baseline(lab)
    assert before == provider.row
    assert set(provider.reads) == {
        "/api/v1/namespaces/payments",
        "/apis/source.toolkit.fluxcd.io/v1/namespaces/payments/ocirepositories/version-1",
        "/apis/helm.toolkit.fluxcd.io/v2/namespaces/payments/helmreleases/portal",
    }
    lab.client.app.state.session_factory.kw["bind"].dispose()
    lab.payload["profile_id"] = "portal"
    lab.change(item, 0, 1, "rollback")
    assert lab.client.post(lab.url, json=lab.payload).status_code == 409
    lab.change(item, 0, 1)
    next_item = lab.complete(1, 13)
    lab.change(next_item, 1, 0, "rollback")
    last = lab.complete(0, 14)
    assert provider.writes == ["patch", "patch"]
    assert provider.row["metadata"]["annotations"][MARKER] == last.split("/")[-1]
    if annotations != "missing":
        assert provider.row["metadata"]["annotations"]["existing"] == "keep"
    with lab.client.app.state.session_factory() as s:
        rows = s.scalars(select(KubernetesHelmRevision).order_by(KubernetesHelmRevision.revision)).all()
        assert [(r.revision, r.previous_id, r.release_uid) for r in rows] == [
            (12, None, UID), (13, rows[0].operation_id, UID), (14, rows[1].operation_id, UID),
        ]
        assert s.scalar(text("SELECT count(*) FROM kubernetes_helm_adoptions")) == 1


@pytest.mark.parametrize("drift", [
    "namespace", "uid", "generation", "revision", "spec", "repo_spec", "repo_uid", "repo_generation",
    "marker", "source", "not_ready", "unknown",
])
def test_drift_cannot_establish_ownership(lab: Fixture, monkeypatch: pytest.MonkeyPatch, drift: str) -> None:
    provider = configure(lab, monkeypatch)
    item = lab.approved()
    row, repo = provider.row, provider.repos["version-1"]
    assert row
    if drift == "namespace":
        provider.ns["metadata"]["uid"] = str(uuid4())
    elif drift in {"uid", "generation"}:
        row["metadata"][drift] = str(uuid4()) if drift == "uid" else 9
    elif drift == "revision":
        row["status"]["history"][0]["version"] += 1
    elif drift == "spec":
        row["spec"]["suspend"] = False
    elif drift == "repo_spec":
        repo["spec"]["interval"] = "2h"
    elif drift == "repo_uid":
        repo["metadata"]["uid"] = str(uuid4())
    elif drift == "repo_generation":
        repo["metadata"]["generation"] = repo["status"]["observedGeneration"] = 2
    elif drift == "marker":
        row["metadata"]["annotations"][MARKER] = str(uuid4())
    elif drift == "source":
        row["status"]["lastAttemptedRevisionDigest"] = REPOS[1]["chart_digest"]
    elif drift == "not_ready":
        repo["status"]["conditions"].clear()
    else:
        monkeypatch.setattr(provider, "get", lambda _: None)
    response = lab.client.post(item + "/execute", json={})
    assert response.json()["status"] == "failed", response.text
    assert not provider.writes
    with lab.client.app.state.session_factory() as s:
        assert not s.scalar(select(KubernetesHelmRevision))
        assert s.scalar(text("SELECT count(*) FROM kubernetes_helm_adoptions")) == 0
