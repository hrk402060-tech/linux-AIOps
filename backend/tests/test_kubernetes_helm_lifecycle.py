"""Closed-loop Helm approval tests with only an in-memory Flux control plane."""
import copy
import hashlib
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from src.models.kubernetes_cluster import KubernetesClusterAudit
from src.services import kubernetes_delivery as delivery
from src.services.kubernetes_delivery_client import Uncertain
from src.services.kubernetes_delivery_types import MARKER
from test_kubernetes_operations import APPROVE, approve, as_user, requester, setup_cluster, submit

pytest_plugins = ("test_kubernetes_clusters_api",)
ENDPOINT = "https://192.0.2.20:6443"
NS = "payments"
UID = str(uuid4())
REPOS = [{
    "repository": f"version-{i}", "repository_uid": str(uuid4()),
    "chart_version": f"1.{i}.0", "chart_digest": "sha256:" + str(i) * 64,
} for i in range(1, 5)]


class Flux:
    def __init__(self) -> None:
        self.row: dict[str, Any] | None = None
        self.repos = {p["repository"]: {
            "metadata": {"uid": p["repository_uid"], "generation": 1, "name": p["repository"], "namespace": NS},
            "spec": {"ref": {"digest": p["chart_digest"]}},
            "status": {"observedGeneration": 1, "conditions": [{"type": "Ready", "status": "True"}],
                       "artifact": {"revision": p["chart_version"] + "@" + p["chart_digest"]}},
        } for p in REPOS}
        self.writes: list[str] = []
        self.wrote = False
        self.drop = False

    def get(self, path: str) -> dict[str, Any] | None:
        if "/ocirepositories/" in path:
            return copy.deepcopy(self.repos[path.split("/")[-1]])
        assert path.endswith("/payments/helmreleases/portal")
        return copy.deepcopy(self.row)

    def create(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        assert self.row is None
        self.writes.append("create")
        self.row = body
        self.row["metadata"].update(uid=UID, generation=1, resourceVersion="51")
        self.wrote = True
        if self.drop:
            raise Uncertain
        return copy.deepcopy(self.row)

    def patch(self, path: str, body: list[dict[str, Any]]) -> dict[str, Any]:
        assert path.endswith("/payments/helmreleases/portal") and self.row
        tests = {x["path"]: x["value"] for x in body if x["op"] == "test"}
        assert tests["/metadata/uid"] == UID
        assert tests["/metadata/resourceVersion"] == self.row["metadata"]["resourceVersion"]
        assert tests["/metadata/generation"] == self.row["metadata"]["generation"]
        assert tests["/metadata/annotations/linux-ops.io~1operation-id"] == self.row["metadata"]["annotations"][MARKER]
        assert tests["/spec"] == self.row["spec"]
        edits = {x["path"]: x["value"] for x in body if x["op"] == "replace"}
        assert len(edits) == 2 and all(x["op"] == "test" for x in body[:-2])
        self.row["metadata"]["annotations"][MARKER] = edits["/metadata/annotations/linux-ops.io~1operation-id"]
        self.row["spec"]["chartRef"]["name"] = edits["/spec/chartRef/name"]
        self.row["metadata"]["generation"] += 1
        self.row["metadata"]["resourceVersion"] += "1"
        self.writes.append("patch")
        self.wrote = True
        if self.drop:
            raise Uncertain
        return copy.deepcopy(self.row)

    def ready(self, target: int, revision: int) -> None:
        assert self.row
        p = REPOS[target]
        self.row["status"] = {
            "observedGeneration": self.row["metadata"]["generation"],
            "conditions": [{"type": "Ready", "status": "True"}],
            "history": [{"status": "deployed", "chartVersion": p["chart_version"],
                         "name": "portal", "namespace": NS, "version": revision}],
            "lastAttemptedRevisionDigest": p["chart_digest"],
        }


class Fixture:
    def __init__(self, client: TestClient, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.client = client
        self.url, self.payload = setup_cluster(client)
        self.payload["profile_id"] = "portal"
        self.plan: dict[str, Any] = dict(
            id="portal", action="helm", label="Portal", identity="delivery", endpoint=ENDPOINT,
            cluster_id=self.url.split("/")[-2], cluster_endpoint=ENDPOINT, namespace=NS, release="portal",
            **REPOS[0],
        )
        self.file = tmp / "plans.json"
        self.file.write_text(json.dumps([self.plan]), encoding="utf-8")
        (tmp / "delivery").mkdir()
        for name in ("ca.crt", "token"):
            (tmp / "delivery" / name).write_bytes(b"isolated-only")
        client.app.state.runtime_settings.kubernetes_delivery_root = str(tmp)
        self.remote = Flux()
        as_user(client)
        requester(client)
        monkeypatch.setattr(delivery, "DeliveryClient", lambda *args, **kwargs: self.remote)

    def change(self, item: str, old: int, target: int, mode: str = "upgrade", **overrides: object) -> None:
        assert self.remote.row
        self.plan.update(**REPOS[target], mode=mode, current={
            **REPOS[old], "operation_id": item.split("/")[-1], "release_uid": UID,
            "generation": self.remote.row["metadata"]["generation"],
            "revision": self.remote.row["status"]["history"][0]["version"], **overrides,
        })
        self.file.write_text(json.dumps([self.plan]), encoding="utf-8")
        self.payload["request_id"] = str(uuid4())

    def approved(self) -> str:
        item = submit(self.client, self.url, self.payload)
        assert self.client.post(item + "/review", json=APPROVE).status_code == 409
        self.client.cookies.set(self.client.app.state.runtime_settings.auth_cookie_name, "review-admin")
        approve(self.client, item)
        requester(self.client)
        return item

    def complete(self, target: int, revision: int) -> str:
        item = self.approved()
        result = self.client.post(item + "/execute", json={}).json()
        assert result["status"] == "running", result
        self.remote.ready(target, revision)
        self.client.app.state.session_factory.kw["bind"].dispose()
        result = self.client.post(item + "/reconcile", json={}).json()
        assert result["status"] == "succeeded", result
        return item


@pytest.fixture(name="lab")
def create_lab(kclient: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fixture:
    return Fixture(kclient, tmp_path, monkeypatch)


def test_existing_install_digest_stays_compatible(lab: Fixture) -> None:
    from src.models.kubernetes_cluster import KubernetesCluster
    from src.services.kubernetes_cluster_target_policy import KubernetesTargetPolicy

    settings = lab.client.app.state.runtime_settings
    policy = KubernetesTargetPolicy.from_settings(settings)
    data = json.dumps(lab.plan, sort_keys=True, separators=(",", ":")).encode()
    expected = hashlib.sha256(data + b"\0isolated-only\0" + policy.digest.encode()).hexdigest()
    with lab.client.app.state.session_factory() as session:
        profile, = delivery.profiles(settings, session.get(KubernetesCluster, lab.plan["cluster_id"]))
        assert profile.digest == expected


def test_upgrade_and_rollback_only_one_verified_step(lab: Fixture) -> None:
    first = lab.complete(0, 1)
    lab.change(first, 0, 1)
    second = lab.complete(1, 2)
    lab.change(second, 1, 2)
    third = lab.complete(2, 3)
    lab.change(third, 2, 0, "rollback")
    assert not lab.client.get(lab.url + "/profiles").json()["items"][0]["available"]
    assert lab.client.post(lab.url, json=lab.payload).status_code == 409
    lab.change(third, 2, 1, "rollback")
    profile, = lab.client.get(lab.url + "/profiles").json()["items"]
    assert all(key in profile["summary"] for key in ("回退", UID, REPOS[2]["chart_digest"], REPOS[1]["chart_digest"]))
    back = lab.complete(1, 4)
    assert lab.remote.writes == ["create", "patch", "patch", "patch"]
    with lab.client.app.state.session_factory() as s:
        rows = s.scalars(select(KubernetesClusterAudit).where(
            KubernetesClusterAudit.trace_id == back.split("/")[-1],
        )).all()
        assert {"pending", "approved", "running", "succeeded"} <= {row.outcome for row in rows}
    lab.change(second, 1, 3, revision=2, generation=2)
    assert lab.client.post(lab.url, json=lab.payload).status_code == 409


@pytest.mark.parametrize("change", ["uid", "generation", "revision", "marker", "source", "destination", "spec", "namespace"])
def test_live_drift_stops_before_patch(lab: Fixture, change: str) -> None:
    first = lab.complete(0, 1)
    lab.change(first, 0, 1)
    item = lab.approved()
    row = lab.remote.row
    assert row
    if change == "uid":
        row["metadata"]["uid"] = str(uuid4())
    elif change == "generation":
        row["metadata"]["generation"] = row["status"]["observedGeneration"] = 9
    elif change == "revision":
        row["status"]["history"][0]["version"] = 2
    elif change == "marker":
        row["metadata"]["annotations"][MARKER] = str(uuid4())
    elif change in ("source", "destination"):
        lab.remote.repos["version-1" if change == "source" else "version-2"]["metadata"]["uid"] = str(uuid4())
    elif change == "spec":
        row["spec"]["install"]["disableHooks"] = False
    else:
        row["spec"]["chartRef"]["namespace"] = "other"
    assert lab.client.post(item + "/execute", json={}).json()["status"] == "failed"
    assert lab.remote.writes == ["create"]


def test_accepted_but_unconfirmed_patch_can_only_be_observed(lab: Fixture) -> None:
    first = lab.complete(0, 1)
    lab.change(first, 0, 1)
    item = lab.approved()
    lab.remote.drop = True
    assert lab.client.post(item + "/execute", json={}).json()["status"] == "unknown"
    assert lab.client.post(item + "/execute", json={}).status_code == 409
    lab.remote.ready(1, 1)
    assert lab.client.post(item + "/reconcile", json={}).json()["status"] != "succeeded"
    lab.remote.ready(1, 2)
    assert lab.client.post(item + "/reconcile", json={}).json()["status"] == "succeeded"
    assert lab.remote.writes == ["create", "patch"]


@pytest.mark.parametrize("drop", [True, False])
def test_no_adoption_without_install_receipt_or_after_replacement(lab: Fixture, drop: bool) -> None:
    item = lab.approved()
    lab.remote.drop = drop
    lab.client.post(item + "/execute", json={})
    lab.remote.ready(0, 1)
    if not drop:
        assert lab.remote.row
        lab.remote.row["metadata"]["uid"] = str(uuid4())
    assert lab.client.post(item + "/reconcile", json={}).json()["status"] == "unknown"
    assert lab.client.post(item + "/execute", json={}).status_code == 409
    lab.change(item, 0, 1)
    assert lab.client.post(lab.url, json=lab.payload).status_code == 409
    assert lab.remote.writes == ["create"]
