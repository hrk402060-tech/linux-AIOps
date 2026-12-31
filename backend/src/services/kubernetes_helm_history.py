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


History = list[tuple[Revision, Operation | None, Adoption | None]]


def _chains(session: Session, cluster_id: str, uids: set[str]) -> dict[str, History]:
    if not uids:
        return {}
    # Include broken links rather than filtering them out. A pending controller
    # acknowledgement is not history until its operation completes verification.
    query = select(Revision, Operation, Adoption).select_from(Revision).outerjoin(
        Operation, Operation.id == Revision.operation_id,
    ).outerjoin(Adoption, Adoption.operation_id == Revision.operation_id).where(
        Revision.cluster_id == cluster_id, Revision.release_uid.in_(uids),
        Revision.verified_at.is_not(None) | (Operation.status == "succeeded"),
    ).order_by(Revision.release_uid, Revision.revision)
    result: dict[str, History] = {}
    for row, operation, adoption in session.execute(query):
        result.setdefault(row.release_uid, []).append((row, operation, adoption))
    return result


def _continuous(row: Revision, op: Operation, adoption: Adoption | None, previous: Revision | None) -> bool:
    if not previous:
        if row.previous_id is not None:
            return False
        if op.action == "helm_adopt":
            return bool(adoption and adoption.cluster_id == row.cluster_id and adoption.release_uid == row.release_uid)
        return op.action == "helm" and not adoption and row.generation == row.revision == 1
    return bool(
        op.action == "helm" and not adoption and row.previous_id == previous.operation_id
        and row.revision == previous.revision + 1 and row.generation == previous.generation + 1
        and row.repository != previous.repository and row.repository_uid != previous.repository_uid
        and row.chart_digest != previous.chart_digest
    )


def _rollback_target(plan: HelmPlan, head: Revision, chain: History) -> Revision | None:
    if not chain or chain[-1][0].operation_id != head.operation_id:
        return None
    latest = chain[-1][1]
    if latest is None:
        return None
    target_id = plan.rollback_operation_id or head.previous_id
    previous = target = None
    for row, op, adoption in chain:
        if (not op or op.status != "succeeded" or op.cluster_id != head.cluster_id
                or not op.reviewer_id or op.reviewer_id == op.requester_id or op.reviewer_revision is None
                or op.cluster_revision != latest.cluster_revision or op.credential_revision != latest.credential_revision
                or op.policy_digest != latest.policy_digest or row.verified_at is None or not row.spec_digest
                or row.scope_digest != head.scope_digest or row.namespace != head.namespace or row.release != head.release
                or not _continuous(row, op, adoption, previous)):
            return None
        if row.operation_id == target_id:
            target = row
        previous = row
    if (not target or target.revision >= head.revision
            or target.repository != plan.repository or target.repository_uid != plan.repository_uid
            or target.chart_digest != plan.chart_digest or target.chart_version != plan.chart_version):
        return None
    return target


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
    chains = _chains(session, cluster_id, {
        p.helm.current.release_uid for p in changes if p.helm.mode == "rollback"
    })
    origins = _origins(session, cluster_id, heads)
    for profile in changes:
        plan = profile.helm
        assert plan and plan.current
        row = heads.get(plan.current.operation_id)
        if not row or not _matches(profile, plan, row):
            assigned = replace(profile, available=False, reason="原发布与本平台最近已核验修订不匹配，禁止接管")
        else:
            assigned = replace(profile, verified_spec=row.spec_digest, origin=origins.get(row.release_uid))
            if plan.mode == "rollback":
                target = _rollback_target(plan, row, chains.get(row.release_uid, []))
                if not target:
                    reason = ("目标工单未通过连续审批历史或来源核验" if plan.rollback_operation_id
                              else "未指定历史工单，只能回退至连续核验的直接上一版本")
                    assigned = replace(profile, available=False, reason=reason)
                elif plan.rollback_operation_id:
                    detail = f"目标修订 {target.revision}，回退跨度 {row.revision - target.revision} 个修订。"
                    assigned = replace(assigned, summary=profile.summary + detail)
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
