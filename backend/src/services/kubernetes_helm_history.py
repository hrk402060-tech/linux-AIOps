"""Link approved Flux operations to server acknowledgements and verified deployments."""
from dataclasses import replace
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from src.models.kubernetes_operation import (
    KubernetesHelmAdoption as Adoption, KubernetesHelmRevision as Revision, KubernetesOperation as Operation,
)
from src.services.kubernetes_delivery_flux_plan import HelmAdoptionPlan, HelmPlan
from src.services.kubernetes_delivery_types import HelmOrigin, HelmReceipt, Outcome, Profile


def _verified(session: Session, cluster_id: str, ids: set[str], *, latest: bool) -> dict[str, Revision]:
    if not ids:
        return {}
    query = select(Revision).join(Operation, Operation.id == Revision.operation_id).where(
        Revision.cluster_id == cluster_id, Revision.operation_id.in_(ids), Revision.verified_at.is_not(None),
        Operation.cluster_id == cluster_id, Operation.status == "succeeded",
        (Operation.action == "helm") | ((Operation.action == "helm_adopt") & Revision.previous_id.is_(None) &
            select(Adoption.operation_id).where(
                Adoption.operation_id == Revision.operation_id, Adoption.release_uid == Revision.release_uid,
                Adoption.cluster_id == cluster_id,
            ).exists()),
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


def _exclude_existing(session: Session, cluster_id: str, profiles: dict[str, Profile]) -> None:
    entries = [(p, p.helm) for p in profiles.values()
               if p.available and isinstance(getattr(p, "helm", None), HelmAdoptionPlan)]
    if not entries:
        return
    known = set(session.scalars(select(Revision.release_uid).where(
        Revision.cluster_id == cluster_id, Revision.release_uid.in_([h.release_uid for _, h in entries]),
    ).distinct()))
    for profile, plan in entries:
        if plan.release_uid in known:
            profiles[profile.id] = replace(profile, available=False, reason="该发布已有平台记录，请核对原工单")


def _origins(session: Session, cluster_id: str, heads: dict[str, Revision]) -> dict[str, HelmOrigin]:
    if not heads:
        return {}
    query = select(Adoption, Revision.repository_uid).join(
        Revision, Revision.operation_id == Adoption.operation_id,
    ).where(Adoption.cluster_id == cluster_id, Adoption.release_uid.in_([r.release_uid for r in heads.values()]))
    return {a.release_uid: HelmOrigin(a.operation_id, a.release_uid, a.namespace_uid, uid,
                                     a.repository_generation, a.repository_spec_digest, a.marker)
            for a, uid in session.execute(query)}


def bind_history(session: Session, cluster_id: str, profiles: dict[str, Profile]) -> None:
    """Batch catalog reads; no provider calls under the cluster lock."""
    _exclude_existing(session, cluster_id, profiles)
    changes = [p for p in profiles.values()
               if p.available and isinstance(getattr(p, "helm", None), HelmPlan) and p.helm.current]
    if not changes:
        return
    heads = _verified(session, cluster_id, {p.helm.current.operation_id for p in changes}, latest=True)
    parents = _verified(session, cluster_id, {r.previous_id for r in heads.values() if r.previous_id}, latest=False)
    origins = _origins(session, cluster_id, heads)
    for profile in changes:
        plan = profile.helm
        assert plan and plan.current
        row = heads.get(plan.current.operation_id)
        if not row or not _matches(profile, plan, row):
            assigned = replace(profile, available=False, reason="原发布与本平台最近已核验修订不匹配，禁止接管")
        elif plan.mode == "rollback" and not _previous(profile, plan, row, parents.get(row.previous_id or "")):
            assigned = replace(profile, available=False, reason="回退仅允许直接上一条已核验的来源和版本")
        else:
            assigned = replace(profile, verified_spec=row.spec_digest, origin=origins.get(row.release_uid))
        profiles[profile.id] = assigned


def _new(row: Operation, profile: Profile, receipt: HelmReceipt) -> Revision:
    plan = profile.helm
    assert plan is not None
    return Revision(
        operation_id=row.id, previous_id=plan.current.operation_id if isinstance(plan, HelmPlan) and plan.current else None,
        cluster_id=row.cluster_id, scope_digest=profile.trust_digest, namespace=plan.namespace, release=plan.release,
        release_uid=receipt.uid, generation=receipt.generation, revision=receipt.revision,
        repository=plan.repository, repository_uid=plan.repository_uid, chart_digest=plan.chart_digest,
        chart_version=plan.chart_version, spec_digest=receipt.spec_digest,
    )


def register(session: Session, row: Operation, profile: Profile, outcome: Outcome, now: datetime) -> Outcome:
    plan, receipt = profile.helm, outcome.receipt
    if (outcome.status != "succeeded" or not receipt or not isinstance(plan, HelmAdoptionPlan)
            or receipt.uid != plan.release_uid or receipt.generation != plan.generation
            or receipt.revision != plan.revision or receipt.spec_digest != plan.spec_digest[7:]):
        reason = outcome.result if outcome.status == "failed" else "核验未能确认发布，未纳管"
        return Outcome("failed", reason)
    baseline = _new(row, profile, receipt)
    baseline.verified_at = now
    session.add(baseline)
    session.flush()
    session.add(Adoption(
        operation_id=row.id, cluster_id=row.cluster_id, release_uid=plan.release_uid,
        namespace_uid=plan.namespace_uid, repository_generation=plan.repository_generation,
        repository_spec_digest=plan.repository_spec_digest[7:], marker=plan.marker,
    ))
    return outcome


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
