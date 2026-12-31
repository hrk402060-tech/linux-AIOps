"""Explicit rollback follows a single approved, verified chain in a synthetic controller."""
import hashlib
import json
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from src.models.kubernetes_cluster import KubernetesCluster
from src.models.kubernetes_operation import (
    KubernetesHelmAdoption as Adoption, KubernetesHelmRevision as Revision, KubernetesOperation as Operation,
)
from src.services import kubernetes_delivery as delivery
from src.services.kubernetes_cluster_target_policy import KubernetesTargetPolicy
from src.services.kubernetes_delivery_flux_plan import HelmPlan
from test_kubernetes_helm_adoption import baseline, configure
from test_kubernetes_helm_lifecycle import Fixture, REPOS, UID, create_lab as create_lab

pytest_plugins = ("test_kubernetes_clusters_api",)


def _id(item: str) -> str:
    return item.rsplit("/", 1)[-1]


def _target(lab: Fixture, item: str) -> None:
    lab.plan["rollback_operation_id"] = _id(item)
    lab.file.write_text(json.dumps([lab.plan]), encoding="utf-8")


def _chain(lab: Fixture, start: str | None = None) -> tuple[str, str, str]:
    revision = 12 if start else 1
    first = start or lab.complete(0, 1)
    lab.change(first, 0, 1)
    second = lab.complete(1, revision + 1)
    lab.change(second, 1, 2)
    third = lab.complete(2, revision + 2)
    lab.change(third, 2, 0, "rollback")
    _target(lab, first)
    return first, second, third


def _option(lab: Fixture) -> dict[str, object]:
    response = lab.client.get(lab.url + "/profiles")
    assert response.status_code == 200, response.text
    return next(item for item in response.json()["items"] if item["id"] == "portal")


def test_previous_approvals_and_legacy_default_are_unchanged(lab: Fixture) -> None:
    first = lab.complete(0, 1)
    settings = lab.client.app.state.runtime_settings
    policy = KubernetesTargetPolicy.from_settings(settings)
    for mode in ("upgrade", "rollback"):
        lab.change(first, 0, 1, mode)
        with lab.client.app.state.session_factory() as db:
            profile, = delivery.profiles(settings, db.get(KubernetesCluster, lab.plan["cluster_id"]))
        payload = json.dumps(lab.plan, sort_keys=True, separators=(",", ":")).encode()
        assert profile.digest == hashlib.sha256(payload + b"\0isolated-only\0" + policy.digest.encode()).hexdigest()
        assert "目标工单" not in profile.summary


def test_explicit_rollback_is_one_new_revision_and_keeps_current_as_parent(lab: Fixture) -> None:
    first, _, third = _chain(lab)
    option = _option(lab)
    assert option["available"]
    summary = str(option["summary"])
    assert all(value in summary for value in (
        "目标工单 " + _id(first), "目标修订 1", "回退跨度 2", _id(third), UID, REPOS[0]["chart_digest"],
    ))
    assert lab.client.post(lab.url, json={**lab.payload, "rollback_operation_id": _id(first)}).status_code == 422
    back = lab.complete(0, 4)
    assert lab.remote.writes == ["create", "patch", "patch", "patch"]
    with lab.client.app.state.session_factory() as db:
        row = db.get(Revision, _id(back))
        assert row.previous_id == _id(third) and row.revision == 4 and row.release_uid == UID
        assert row.repository_uid == REPOS[0]["repository_uid"] and row.verified_at
        assert db.get(Operation, _id(back)).summary == summary
        assert len(db.scalars(select(Revision)).all()) == 4


def test_explicit_rollback_to_adoption_preserves_origin_checks(
    lab: Fixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    remote = configure(lab, monkeypatch)
    start = baseline(lab)
    lab.payload["profile_id"] = "portal"
    _chain(lab, start)
    assert "目标修订 12" in str(_option(lab)["summary"])
    approved = lab.approved()
    remote.repos[REPOS[0]["repository"]]["spec"]["interval"] = "3h"
    assert lab.client.post(approved + "/execute", json={}).json()["status"] == "failed"
    assert remote.writes == ["patch", "patch"]
    with lab.client.app.state.session_factory() as db:
        db.delete(db.get(Adoption, _id(start)))
        db.commit()
    assert not _option(lab)["available"]


def test_only_rollback_accepts_an_explicit_ancestor_and_never_null(lab: Fixture) -> None:
    with pytest.raises(ValidationError):
        HelmPlan.model_validate({**lab.plan, "rollback_operation_id": str(uuid4())})
    first = lab.complete(0, 1)
    lab.change(first, 0, 1)
    with pytest.raises(ValidationError):
        HelmPlan.model_validate({**lab.plan, "rollback_operation_id": str(uuid4())})
    for invalid in (_id(first), "current", "", None, False):
        with pytest.raises(ValidationError):
            HelmPlan.model_validate({**lab.plan, "mode": "rollback", "rollback_operation_id": invalid})


def test_orphan_gaps_or_untrusted_anchors_never_offer_rollback(lab: Fixture) -> None:
    first, second, third = _chain(lab)
    assert _option(lab)["available"]
    for model, item, field, value in (
        (Revision, first, "scope_digest", "f" * 64),
        (Revision, second, "scope_digest", "a" * 64),
        (Revision, second, "previous_id", None),
        (Revision, third, "previous_id", _id(first)),
        (Revision, second, "verified_at", None),
        (Revision, second, "generation", 5),
        (Revision, second, "revision", 3),
        (Revision, second, "release_uid", str(uuid4())),
        (Revision, second, "namespace", "other"),
        (Revision, first, "repository_uid", str(uuid4())),
        (Revision, first, "chart_version", "1.1.9"),
        (Operation, second, "status", "failed"),
        (Operation, second, "reviewer_id", None),
        (Operation, second, "credential_revision", 77),
        (Operation, second, "policy_digest", "e" * 64),
    ):
        with lab.client.app.state.session_factory() as db:
            row = db.get(model, _id(item))
            original = getattr(row, field)
            setattr(row, field, value)
            db.commit()
            assert not _option(lab)["available"], field
            setattr(row, field, original)
            db.commit()
    for rejected in [str(uuid4()), _id(second)]:
        _target(lab, rejected)
        assert not _option(lab)["available"]
        assert lab.client.post(lab.url, json=lab.payload).status_code == 409
    assert lab.remote.writes == ["create", "patch", "patch"]


def test_approval_cannot_move_to_another_historical_operation_or_changed_summary(lab: Fixture) -> None:
    first, _, third = _chain(lab)
    fourth = lab.complete(0, 4)
    lab.change(fourth, 0, 3)
    lab.plan.pop("rollback_operation_id")
    lab.file.write_text(json.dumps([lab.plan]), encoding="utf-8")
    fifth = lab.complete(3, 5)
    lab.change(fifth, 3, 0, "rollback")
    _target(lab, first)
    item = lab.approved()
    _target(lab, fourth)
    assert _option(lab)["available"]
    assert lab.client.post(item + "/execute", json={}).status_code == 409
    _target(lab, first)
    with lab.client.app.state.session_factory() as db:
        row = db.get(Operation, _id(item))
        row.summary = row.summary.replace(_id(first), _id(third))
        db.commit()
    assert lab.client.post(item + "/execute", json={}).status_code == 409
    assert len(lab.remote.writes) == 5
