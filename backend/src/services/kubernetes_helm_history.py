"""Link approved Flux operations to server acknowledgements and verified deployments."""
from dataclasses import replace
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from src.models.kubernetes_operation import KubernetesHelmRevision as Revision, KubernetesOperation as Operation
from src.services.kubernetes_delivery_flux_plan import HelmPlan
from src.services.kubernetes_delivery_types import HelmReceipt, Outcome, Profile


def _verified(session: Session, cluster_id: str, ids: set[str], *, latest: bool) -> dict[str, Revision]:
    if not ids:
        return {}
    query = select(Revision).join(Operation, Operation.id == Revision.operation_id).where(
        Revision.cluster_id == cluster_id, Revision.operation_id.in_(ids), Revision.verified_at.is_not(None),
        Operation.cluster_id == cluster_id, Operation.action == "helm", Operation.status == "succeeded",
        Operation.reviewer_id.is_not(None), Operation.reviewer_id != Operation.requester_id,
    )
    if latest:
        newer = aliased(Revision)
        query = query.where(~select(newer.operation_id).where(
            newer.cluster_id == Revision.cluster_id, newer.release_uid == Revision.release_uid,
            newer.revision > Revision.revision, newer.verified_at.is_not(None),
        ).exists())
    return {row.operation_id: row for row in session.scalars(query)}


def _matches(profile: Profile, plan: HelmPlan, row: Revision | None) -> bool:
    old = plan.current
    return bool(
        row and old and row.scope_digest == profile.trust_digest
        and row.namespace == plan.namespace and row.release == plan.release
        and row.release_uid == old.release_uid and row.generation == old.generation
        and row.revision == old.revision and row.repository == old.repository
        and row.repository_uid == old.repository_uid and row.chart_version == old.chart_version
        and row.chart_digest == old.chart_digest
    )


def _previous(profile: Profile, plan: HelmPlan, row: Revision, parent: Revision | None) -> bool:
    return bool(
        parent and parent.scope_digest == profile.trust_digest and parent.release_uid == row.release_uid
        and parent.namespace == row.namespace and parent.release == row.release
        and parent.revision + 1 == row.revision and parent.generation + 1 == row.generation
        and parent.repository == plan.repository and parent.repository_uid == plan.repository_uid
        and parent.chart_digest == plan.chart_digest and parent.chart_version == plan.chart_version
    )


def bind_history(session: Session, cluster_id: str, profiles: dict[str, Profile]) -> None:
    """At most two bounded reads per catalog, never a provider call under the cluster lock."""
    changes = [p for p in profiles.values() if p.available and getattr(p, "helm", None) and p.helm.current]
    if not changes:
        return
    heads = _verified(session, cluster_id, {p.helm.current.operation_id for p in changes}, latest=True)
    parents = _verified(session, cluster_id, {r.previous_id for r in heads.values() if r.previous_id}, latest=False)
    for profile in changes:
        plan = profile.helm
        assert plan and plan.current
        row = heads.get(plan.current.operation_id)
        if not row or not _matches(profile, plan, row):
            assigned = replace(profile, available=False, reason="原发布与本平台最近已核验修订不匹配，禁止接管")
        elif plan.mode == "rollback" and not _previous(profile, plan, row, parents.get(row.previous_id or "")):
            assigned = replace(profile, available=False, reason="回退仅允许直接上一条已核验的来源和版本")
        else:
            assigned = replace(profile, verified_spec=row.spec_digest)
        profiles[profile.id] = assigned


def _new(row: Operation, profile: Profile, receipt: HelmReceipt) -> Revision:
    plan = profile.helm
    assert plan is not None
    return Revision(
        operation_id=row.id, previous_id=plan.current.operation_id if plan.current else None,
        cluster_id=row.cluster_id, scope_digest=profile.trust_digest, namespace=plan.namespace, release=plan.release,
        release_uid=receipt.uid, generation=receipt.generation, revision=receipt.revision,
        repository=plan.repository, repository_uid=plan.repository_uid, chart_digest=plan.chart_digest,
        chart_version=plan.chart_version, spec_digest=receipt.spec_digest,
    )


def observe(session: Session, row: Operation, profile: Profile, outcome: Outcome,
            now: datetime, *, reconcile: bool) -> Outcome:
    """Initial creation requires the UID from POST; a lost PATCH already has an approved UID."""
    plan, receipt = profile.helm, outcome.receipt
    if not plan or not receipt:
        if outcome.status == "succeeded":
            return Outcome("unknown", "缺少经过核对的发布回执")
        return outcome
    stored = session.get(Revision, row.id, populate_existing=True)
    if not stored:
        if reconcile and not plan.current:
            return Outcome("unknown", "缺少初装 UID 回执，不能认领同名对象")
        stored = _new(row, profile, receipt)
        session.add(stored)
    if (stored.release_uid != receipt.uid or stored.generation != receipt.generation
            or stored.revision != receipt.revision or stored.spec_digest != receipt.spec_digest
            or stored.scope_digest != profile.trust_digest):
        return Outcome("unknown", "发布身份或规格与原始回执不符")
    if outcome.status == "succeeded":
        stored.verified_at = now
    return outcome
