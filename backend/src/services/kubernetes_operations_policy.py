from dataclasses import dataclass
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.config import Settings
from src.models.auth import User
from src.models.kubernetes_cluster import KubernetesCluster
from src.models.kubernetes_operation import KubernetesOperation as Operation
from src.services import kubernetes_delivery
from src.services.kubernetes_cluster_target_policy import KubernetesTargetPolicy, KubernetesTargetPolicyError
from src.services.kubernetes_delivery_types import Blocked, Profile
from src.services.kubernetes_helm_history import bind_history
from src.services.kubernetes_overview import overview
from src.services.kubernetes_overview_jobs import db_now, utc

IN_PROGRESS = {"running", "unknown"}
REVIEWABLE = {"pending", "approved"}


def active_admins(
    session: Session, ids: set[str], now: datetime, lock: bool = False,
) -> dict[str, int]:
    query = select(User.id, User.access_revision).where(
        User.id.in_(ids), User.enabled.is_(True), User.role == "admin", User.must_change_password.is_(False),
        User.locked_until.is_(None) | (User.locked_until <= now),
    ).order_by(User.id)
    return dict(session.execute(query.with_for_update() if lock else query).all())


def valid_snapshot(session: Session, cluster: KubernetesCluster, policy: KubernetesTargetPolicy) -> bool:
    current = overview(session, cluster, policy)
    counts = current.get("counts")
    return bool(
        current.get("freshness") == "fresh" and current.get("collection_state") == "complete"
        and current.get("run_id") and current["run_id"] == current.get("snapshot_run_id")
        and current.get("observed_at") and isinstance(counts, dict)
        and type(counts.get("nodes")) is int and counts["nodes"] > 0
        and type(counts.get("nodes_ready")) is int and counts["nodes_ready"] == counts["nodes"]
    )


@dataclass(frozen=True)
class Scope:
    cluster: KubernetesCluster
    digest: str
    blocked: str
    plans: dict[str, Profile]
    admins: dict[str, int]
    now: datetime
    busy: bool
    actor: str
    catalog_error: bool

    def profile(self, profile_id: str) -> Profile:
        item = self.plans.get(profile_id)
        if not item or not item.available or not self.digest:
            raise HTTPException(status_code=409, detail="变更方案或集群策略不可用，请刷新后重试")
        if self.blocked:
            raise HTTPException(status_code=409, detail=self.blocked)
        return item

    def bound(self, row: Operation) -> bool:
        item = self.plans.get(row.profile_id)
        if item and getattr(getattr(item, "helm", None), "rollback_operation_id", None):
            if row.summary != item.summary or row.label != item.label:
                return False
        return bool(
            self.digest and item and item.available and item.action == row.action
            and item.digest == row.profile_digest and row.policy_digest == self.digest
            and self.cluster.id == row.cluster_id and self.cluster.revision == row.cluster_revision
            and self.cluster.credential_revision == row.credential_revision
            and self.cluster.lifecycle == "active"
        )

    def eligible(self, row: Operation) -> bool:
        return (
            not self.blocked and self.bound(row) and self.now < utc(row.expires_at)
            and self.admins.get(row.requester_id) == row.requester_revision
            and (not row.reviewer_id or self.admins.get(row.reviewer_id) == row.reviewer_revision)
        )

    def can_review(self, row: Operation) -> bool:
        return row.status == "pending" and self.actor != row.requester_id and self.eligible(row)

    def can_execute(self, row: Operation) -> bool:
        return bool(
            row.status == "approved" and self.actor == row.requester_id and row.reviewer_id
            and row.reviewer_id != self.actor and not self.busy and self.eligible(row)
        )

    def adoption_valid(self, row: Operation) -> bool:
        return bool(row.action == "helm_adopt" and row.reviewer_id and row.reviewer_id != row.requester_id
                    and self.eligible(row) and row.active_cluster_id == row.cluster_id)

    def catalog(self) -> list[dict[str, object]]:
        if self.catalog_error:
            raise HTTPException(status_code=503, detail="变更方案配置暂不可用，请核对配置后重试")
        return [{
            "id": p.id, "action": p.action, "label": p.label, "summary": p.summary,
            "available": p.available and not self.blocked, "reason": self.blocked if p.available else p.reason,
        } for p in self.plans.values()]


def _readiness(
    session: Session, cluster: KubernetesCluster, settings: Settings, check_snapshot: bool,
) -> tuple[str, str]:
    try:
        policy = KubernetesTargetPolicy.from_settings(settings)
        policy.require_configured()
    except KubernetesTargetPolicyError:
        return "", "集群目标策略不可用"
    if (cluster.lifecycle != "active" or cluster.connection_status != "connected"
            or cluster.authorization_status != "verified"):
        return policy.digest, "集群连接或授权尚未就绪"
    if check_snapshot and not valid_snapshot(session, cluster, policy):
        return policy.digest, "请先获取完整有效的采集快照，并确认全部节点就绪"
    return policy.digest, ""


def scope_for(
    session: Session, cluster: KubernetesCluster, settings: Settings, principal: AuthPrincipal,
    rows: list[Operation], *, lock: bool = False, check_snapshot: bool = True,
) -> Scope:
    assert principal.user_id is not None
    ids = {p for row in rows for p in (row.requester_id, row.reviewer_id) if p}
    admins = active_admins(session, ids | {principal.user_id}, db_now(session), lock)
    if principal.user_id not in admins:
        raise HTTPException(status_code=403, detail="当前账号已失去管理权限")
    catalog_error = False
    try:
        plans = {p.id: p for p in kubernetes_delivery.profiles(settings, cluster)}
    except Blocked:
        plans = {}
        catalog_error = True
    bind_history(session, cluster.id, plans)
    digest, blocked = _readiness(session, cluster, settings, check_snapshot and bool(plans))
    busy = session.scalar(select(Operation.id).where(Operation.active_cluster_id == cluster.id)) is not None
    return Scope(cluster, digest, blocked, plans, admins, db_now(session), busy, principal.user_id, catalog_error)


def serialize(row: Operation, scope: Scope) -> dict[str, object]:
    expired = row.status in REVIEWABLE and scope.now >= utc(row.expires_at)
    result = row.result
    if not expired and row.status in REVIEWABLE and not scope.eligible(row):
        result = scope.blocked or "集群、方案或管理员权限已变更，请重新申请"
    elif scope.busy and row.status == "approved" and not expired:
        result = "该集群有尚未结束的变更，请先核对结果"
    return {
        "id": row.id, "trace_id": row.id, "profile_id": row.profile_id, "action": row.action,
        "label": row.label, "summary": row.summary, "cluster_revision": row.cluster_revision,
        "status": "expired" if expired else row.status, "reason": row.reason, "result": result,
        "requested_by": row.requested_by, "reviewed_by": row.reviewed_by, "review_reason": row.review_reason,
        "created_at": utc(row.created_at), "expires_at": utc(row.expires_at), "updated_at": utc(row.updated_at),
        "can_review": scope.can_review(row), "can_execute": scope.can_execute(row),
        "can_reconcile": row.status in IN_PROGRESS,
    }
