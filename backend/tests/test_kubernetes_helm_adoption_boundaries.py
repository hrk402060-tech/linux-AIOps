import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from src.models.auth import User
from src.models.kubernetes_cluster import KubernetesCluster
from src.models.kubernetes_operation import KubernetesHelmAdoption, KubernetesHelmRevision, KubernetesOperation
from src.services import kubernetes_delivery as delivery, kubernetes_delivery_flux as flux
from src.services.kubernetes_delivery_client import DeliveryClient, Uncertain
from src.services.kubernetes_delivery_flux_plan import HelmAdoptionPlan
from src.services.kubernetes_delivery_types import Blocked, HelmOrigin, MARKER, Outcome
from test_kubernetes_helm_adoption import baseline, configure, NAMESPACE
from test_kubernetes_helm_lifecycle import ENDPOINT, Fixture, NS, REPOS, UID, create_lab as create_lab

pytest_plugins = ("test_kubernetes_clusters_api",)


@pytest.mark.parametrize("annotations", [None, {}, {"original": "keep"}, {MARKER: str(uuid4())}])
def test_first_patch_is_restricted_to_the_verified_origin(annotations: dict[str, str] | None) -> None:
    parent, operation = str(uuid4()), str(uuid4())
    plan = flux.HelmPlan.model_validate({
        "id": "upgrade", "action": "helm", "identity": "delivery", "endpoint": ENDPOINT,
        "cluster_id": "demo", "cluster_endpoint": ENDPOINT, "namespace": NS, "release": "portal",
        "mode": "upgrade", "label": "Portal", **REPOS[1],
        "current": dict(operation_id=parent, release_uid=UID, generation=8, revision=12, **REPOS[0]),
    })
    version = "test-resource-version"
    client = DeliveryClient.__new__(DeliveryClient)
    client.operation_id = operation
    client.origin = HelmOrigin(parent, UID, NAMESPACE, REPOS[0]["repository_uid"], 1, "1" * 64,
                               (annotations or {}).get(MARKER))
    client._prior_meta = {"resourceVersion": version}
    if annotations is not None:
        client._prior_meta["annotations"] = annotations
    path = f"/apis/helm.toolkit.fluxcd.io/v2/namespaces/{NS}/helmreleases/portal"
    patch = flux.patch_body(plan, operation, version, flux._spec(plan, REPOS[0]["repository"]),
                            client.origin, annotations)
    client._check_release_patch(path, patch, plan)
    patch[-1]["value"] = {"other": "changed"}
    with pytest.raises(Blocked):
        client._check_release_patch(path, patch, plan)


@pytest.mark.parametrize("event", ["reviewer", "requester", "expiry", "removed", "aborted"])
def test_revalidate_after_remote_read(lab: Fixture, monkeypatch: pytest.MonkeyPatch, event: str) -> None:
    provider = configure(lab, monkeypatch)
    item = lab.approved()
    execute = delivery.execute
    factory = lab.client.app.state.session_factory

    def changed(*args: object, **kwargs: object) -> Outcome:
        result = execute(*args, **kwargs)
        assert result.status == "succeeded"
        with factory.begin() as session:
            if event == "reviewer":
                session.execute(update(User).where(User.username == "review-admin").values(enabled=False))
            elif event == "requester":
                session.execute(update(User).where(User.username == "cluster-admin").values(enabled=False))
            elif event == "expiry":
                session.execute(update(KubernetesOperation).values(
                    expires_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
            elif event == "removed":
                lab.file.with_name("helm-adoptions.json").write_text("[]", encoding="utf-8")
            else:
                raise TimeoutError("no response")
        return result

    monkeypatch.setattr(delivery, "execute", changed)
    response = lab.client.post(item + "/execute", json={})
    if event == "requester":
        assert response.status_code == 403 and "profile_id" not in response.text
    else:
        assert response.json()["status"] == "failed" and "no response" not in response.text
    with factory() as session:
        assert session.scalar(select(KubernetesHelmAdoption)) is None
        assert session.scalar(select(KubernetesHelmRevision)) is None
        row = session.scalar(select(KubernetesOperation))
        assert row.active_cluster_id is None and row.status == "failed"
    assert not provider.writes


def test_manifest_is_separate_duplicate_ids_cannot_be_selected(lab: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    provider = configure(lab, monkeypatch)
    f = lab.file.with_name("helm-adoptions.json")
    data, = json.loads(f.read_text())
    f.write_text(json.dumps([{**data, "id": "portal"}]))
    lab.file.write_text(json.dumps([lab.plan, {**lab.plan, "id": "second", "cluster_id": "other"}]))
    other = KubernetesCluster(id="other", endpoint=lab.plan["endpoint"], revision=1, credential_revision=1)
    unrelated, = delivery.profiles(lab.client.app.state.runtime_settings, other)
    assert unrelated.id == "second" and unrelated.available
    assert lab.client.get(lab.url + "/profiles").status_code == 503
    f.write_text("[]")
    lab.file.write_text(json.dumps([data]))
    assert lab.client.post(lab.url, json=lab.payload).status_code == 409
    assert not provider.reads


@pytest.mark.parametrize("invalid", [True, 23, "   "])
def test_resource_version_must_allow_safe_followup(
    lab: Fixture, monkeypatch: pytest.MonkeyPatch, invalid: object,
) -> None:
    provider = configure(lab, monkeypatch)
    item = lab.approved()
    assert provider.row
    provider.row["metadata"]["resourceVersion"] = invalid
    assert lab.client.post(item + "/execute", json={}).json()["status"] == "failed"
    assert not provider.writes


@pytest.mark.parametrize("drift", ["marker", "namespace", "spec", "rollback_source"])
def test_origin_proof_required_on_first_change_and_return(
    lab: Fixture, monkeypatch: pytest.MonkeyPatch, drift: str,
) -> None:
    provider = configure(lab, monkeypatch)
    first = baseline(lab)
    lab.payload["profile_id"] = "portal"
    lab.change(first, 0, 1)
    if drift == "rollback_source":
        second = lab.complete(1, 13)
        lab.change(second, 1, 0, "rollback")
    item = lab.approved()
    assert provider.row
    if drift == "marker":
        provider.row["metadata"]["annotations"][MARKER] = str(uuid4())
    elif drift == "namespace":
        provider.ns["metadata"]["uid"] = str(uuid4())
    else:
        provider.repos["version-1"]["spec"]["interval"] = "2h"
    assert lab.client.post(item + "/execute", json={}).json()["status"] == "failed"
    assert len(provider.writes) == int(drift == "rollback_source")


def test_transport_never_writes_or_reads_other_objects(lab: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    configure(lab, monkeypatch)
    plan = HelmAdoptionPlan.model_validate(json.loads(lab.file.with_name("helm-adoptions.json").read_text())[0])
    client = DeliveryClient.__new__(DeliveryClient)
    client.plan = plan
    for path in ("/api/v1/namespaces/other", "/api/v1/namespaces/payments/secrets",
                 "/apis/helm.toolkit.fluxcd.io/v2/namespaces/payments/helmreleases/other"):
        with pytest.raises(Blocked):
            client.get(path)
    for method in ("PATCH", "POST", "PUT", "DELETE"):
        with pytest.raises(Blocked):
            client._send(method, "/api/v1/namespaces/payments", None)


def test_unreachable_read_does_not_block_cluster(lab: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    provider = configure(lab, monkeypatch)
    item = lab.approved()

    def offline(path: str) -> None:
        raise Uncertain

    monkeypatch.setattr(provider, "get", offline)
    assert lab.client.post(item + "/execute", json={}).json()["status"] == "failed"
    assert not provider.writes
    with lab.client.app.state.session_factory() as s:
        assert not s.scalar(select(KubernetesHelmRevision))
        assert s.scalar(select(KubernetesOperation)).active_cluster_id is None
