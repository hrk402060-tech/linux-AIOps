from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Event
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from src.models.kubernetes_operation import KubernetesHelmRevision
from src.services import kubernetes_delivery as delivery
from src.services import kubernetes_delivery_flux as flux
from src.services.kubernetes_delivery_client import DeliveryClient, Uncertain
from src.services.kubernetes_delivery_types import Blocked, Object, Outcome
from test_kubernetes_helm_lifecycle import ENDPOINT, Fixture, Flux, create_lab as create_lab, NS, REPOS, UID

pytest_plugins = ("test_kubernetes_clusters_api",)


def install_plan() -> flux.HelmPlan:
    return flux.HelmPlan(id="test", action="helm", identity="fixture", endpoint=ENDPOINT, cluster_id="qa",
                         cluster_endpoint=ENDPOINT, label="Portal", namespace=NS, release="portal", **REPOS[0])


@pytest.mark.parametrize("field", ["name", "namespace", "generation", "observed", "stale", "busy", "duplicate"])
def test_source_must_be_current_and_identifiable(field: str) -> None:
    provider = Flux()
    repo = provider.repos["version-1"]
    if field in ("name", "namespace"):
        repo["metadata"].pop(field)
    elif field == "generation":
        repo["metadata"]["generation"] = repo["status"]["observedGeneration"] = 0
    elif field == "observed":
        repo["status"]["observedGeneration"] = True
    elif field == "stale":
        repo["status"]["conditions"][0]["observedGeneration"] = 0
    else:
        kind = "Ready" if field == "duplicate" else "Reconciling"
        repo["status"]["conditions"].append({"type": kind, "status": "True"})
    with pytest.raises(Blocked):
        flux.run(install_plan(), provider, str(uuid4()), check=False)
    assert not provider.writes


@pytest.mark.parametrize("field", ["ready", "source", "version", "revision", "spec"])
def test_reconciliation_requires_current_release_and_source(field: str) -> None:
    provider, plan, op = Flux(), install_plan(), str(uuid4())
    flux.run(plan, provider, op, check=False)
    provider.ready(0, 1)
    assert provider.row
    if field == "ready":
        provider.row["status"]["conditions"][0]["observedGeneration"] = 0
    elif field == "source":
        provider.repos["version-1"]["metadata"]["uid"] = str(uuid4())
    elif field == "version":
        provider.row["status"]["history"][0]["chartVersion"] = "9.0.0"
    elif field == "revision":
        provider.row["status"]["lastAttemptedRevisionDigest"] = REPOS[1]["chart_digest"]
    else:
        provider.row["spec"]["valuesFrom"] = [{"name": "unapproved"}]
    assert flux.run(plan, provider, op, check=True).status != "succeeded"
    assert provider.writes == ["create"]


@pytest.mark.parametrize("delay_post", [False, True])
def test_late_success_cannot_clear_a_newer_unknown_but_post_receipt_survives(
    lab: Fixture, monkeypatch: pytest.MonkeyPatch, delay_post: bool,
) -> None:
    item = lab.approved()
    entered, release = Event(), Event()
    pause = "execute" if delay_post else "reconcile"
    original = getattr(delivery, pause)

    def delayed(*args: object, **kwargs: object) -> Outcome:
        result = original(*args, **kwargs)
        if not entered.is_set():
            entered.set()
            assert release.wait(15)
        return result

    monkeypatch.setattr(delivery, pause, delayed)
    if not delay_post:
        assert lab.client.post(item + "/execute", json={}).json()["status"] == "running"
        lab.remote.ready(0, 1)
    with ThreadPoolExecutor(max_workers=1) as pool:
        late = pool.submit(lab.client.post, f"{item}/{pause}", json={})
        try:
            assert entered.wait(10)
            assert lab.remote.row
            if not delay_post:
                lab.remote.row["metadata"]["uid"] = str(uuid4())
            assert lab.client.post(item + "/reconcile", json={}).json()["status"] == "unknown"
        finally:
            release.set()
        assert late.result(timeout=10).json()["status"] == "unknown"
    with lab.client.app.state.session_factory() as session:
        receipt = session.scalar(select(KubernetesHelmRevision))
        assert receipt and receipt.release_uid == UID and not receipt.verified_at
    if delay_post:
        lab.remote.ready(0, 1)
        assert lab.client.post(item + "/reconcile", json={}).json()["status"] == "succeeded"
    assert lab.remote.writes == ["create"]


def test_transport_accepts_only_the_bound_patch(lab: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    first = lab.complete(0, 1)
    lab.change(first, 0, 1)
    plan = flux.HelmPlan.model_validate(lab.plan)
    client = DeliveryClient.__new__(DeliveryClient)
    client.operation_id = str(uuid4())
    client.plan = plan
    client.check, client.wrote = False, False
    path = f"/apis/helm.toolkit.fluxcd.io/v2/namespaces/{NS}/helmreleases/portal"
    assert lab.remote.row
    patch = flux.patch_body(plan, client.operation_id, "51", lab.remote.row["spec"])
    called = []

    def send(method: str, url: str, body: list[Object]) -> Object:
        called.append((method, url, body))
        return {}

    with monkeypatch.context() as mocked:
        mocked.setattr(client, "_send", send)
        with pytest.raises(Blocked):
            client.patch(path + "-other", patch)
        with pytest.raises(Blocked):
            client.create(path.rsplit("/", 1)[0], {})
        for index, field, value in [
            (0, "value", str(uuid4())), (2, "value", True), (3, "path", "/spec/serviceAccountName"),
            (5, "value", "unapproved"), (6, "op", "add"), (6, "value", str(uuid4())),
        ]:
            tampered = deepcopy(patch)
            tampered[index][field] = value
            with pytest.raises(Blocked):
                client.patch(path, tampered)
        assert not called
        client.patch(path, patch)
        assert called == [("PATCH", path, patch)]
    client.check = True
    with pytest.raises(Uncertain):
        client.patch(path, patch)


@pytest.mark.parametrize("extra", [
    {"mode": "rollback"}, {"mode": "upgrade"}, {"mode": "script"},
    {"values": {}}, {"script": "not-allowed"}, {"namespace": "default"},
])
def test_only_explicit_changes_are_accepted(lab: Fixture, extra: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        flux.HelmPlan.model_validate({**lab.plan, **extra})


def test_approved_upgrades_expire_on_scope_change_and_reject_older_versions(lab: Fixture) -> None:
    first = lab.complete(0, 1)
    lab.change(first, 0, 1)
    for changes in ({"chart_version": "1.0.0"}, {"repository_uid": REPOS[0]["repository_uid"]},
                    {"chart_digest": REPOS[0]["chart_digest"]}):
        with pytest.raises(ValidationError):
            flux.HelmPlan.model_validate({**lab.plan, **changes})
    item = lab.approved()
    (lab.file.parent / "delivery" / "ca.crt").write_bytes(b"changed-trust-fixture")
    assert not lab.client.get(lab.url + "/profiles").json()["items"][0]["available"]
    assert lab.client.post(item + "/execute", json={}).status_code == 409
    assert lab.remote.writes == ["create"]
