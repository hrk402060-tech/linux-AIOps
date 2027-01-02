from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.config import Settings
from src.models.kubernetes_cluster import KubernetesCluster
from src.models.kubernetes_operation import KubernetesOperation as Operation
from src.services import kubernetes_clusters as clusters
from src.services import kubernetes_delivery as delivery
from src.services.kubernetes_delivery_types import Name, Outcome
from src.services.kubernetes_helm_approvals import cluster_for_update
from src.services.kubernetes_helm_history import observe, register
from src.services.kubernetes_operations_policy import IN_PROGRESS, Scope, scope_for, serialize
from src.services.kubernetes_overview_jobs import db_now

logger = logging.getLogger(__name__)
Reason = Annotated[str, Field(min_length=5, max_length=300, pattern=r"^[^\x00-\x1f\x7f]+$")]


class Confirmation(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)


class Submission(Confirmation):
    expected_revision: int = Field(ge=1, le=2147483647)
    profile_id: Name
    request_id: str = Field(min_length=36, max_length=36)
    reason: Reason

    @field_validator("request_id")
    @classmethod
    def canonical_id(cls, value: str) -> str:
        parsed = str(UUID(value))
        if parsed != value.lower():
            raise ValueError("请求标识无效")
        return parsed


class Review(Confirmation):
    decision: Literal["approve", "reject"]
    reason: Reason


@dataclass
class Operations:
    session: Session
    settings: Settings
    principal: AuthPrincipal
    cluster_id: str

    def _scope(
        self, cluster: KubernetesCluster, *rows: Operation, lock: bool = True, check_snapshot: bool = True,
    ) -> Scope:
        return scope_for(self.session, cluster, self.settings, self.principal, list(rows),
                         lock=lock, check_snapshot=check_snapshot)

    def _item(self, operation_id: str) -> Operation:
        item = self.session.scalar(select(Operation).where(
            Operation.id == operation_id, Operation.cluster_id == self.cluster_id, Operation.action != "helm_cli",
        ).with_for_update().execution_options(populate_existing=True))
        if item is None:
            raise HTTPException(status_code=404, detail="变更记录不存在")
        return item

    def _save(self, row: Operation, action: str) -> None:
        clusters._audit(self.session, self.cluster_id, self.principal.username,
                        action, row.status, row.id, row.action)
        clusters._commit(self.session)

    def profiles(self, cluster: KubernetesCluster) -> dict[str, object]:
        return {"items": self._scope(cluster, lock=False).catalog()}

    def page(self, cluster: KubernetesCluster, offset: int, limit: int) -> dict[str, object]:
        query = select(Operation).where(Operation.cluster_id == self.cluster_id, Operation.action != "helm_cli")
        total = self.session.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = list(self.session.scalars(query.order_by(
            Operation.created_at.desc(), Operation.id.desc(),
        ).offset(offset).limit(limit)))
        scope = self._scope(cluster, *rows, lock=False, check_snapshot=any(
            row.status in {"pending", "approved"} for row in rows
        ))
        return {"items": [serialize(row, scope) for row in rows], "total": total}

    def _existing(self, payload: Submission) -> Operation | None:
        old = self.session.scalar(select(Operation).where(
            Operation.cluster_id == self.cluster_id, Operation.requester_id == self.principal.user_id,
            Operation.request_id == payload.request_id, Operation.action != "helm_cli",
        ))
        if old and (old.profile_id != payload.profile_id or old.cluster_revision != payload.expected_revision
                    or old.reason != payload.reason):
            raise HTTPException(status_code=409, detail="请求标识已用于另一份变更申请")
        return old

    def submit(self, payload: Submission) -> dict[str, object]:
        cluster = cluster_for_update(self.session, self.cluster_id)
        old = self._existing(payload)
        if old:
            return serialize(old, self._scope(cluster, old, lock=False))
        if cluster.revision != payload.expected_revision:
            raise HTTPException(status_code=409, detail="集群配置已变化，请刷新后重新申请")
        scope = self._scope(cluster)
        profile = scope.profile(payload.profile_id)
        row = Operation(
            id=str(uuid4()), cluster_id=cluster.id, request_id=payload.request_id,
            cluster_revision=cluster.revision, credential_revision=cluster.credential_revision,
            policy_digest=scope.digest, profile_id=profile.id, profile_digest=profile.digest,
            action=profile.action, label=profile.label, summary=profile.summary, status="pending",
            reason=payload.reason, requester_id=scope.actor, requested_by=self.principal.username,
            requester_revision=scope.admins[scope.actor], created_at=scope.now, updated_at=scope.now,
            expires_at=scope.now + timedelta(minutes=30),
        )
        self.session.add(row)
        try:
            self._save(row, "operation_submit")
        except clusters.KubernetesClusterConflict:
            concurrent = self._existing(payload)
            if concurrent is None:
                raise
            return serialize(concurrent, self._scope(cluster, concurrent, lock=False))
        return serialize(row, scope)

    def review(self, operation_id: str, payload: Review) -> dict[str, object]:
        cluster = cluster_for_update(self.session, self.cluster_id)
        row = self._item(operation_id)
        scope = self._scope(cluster, row)
        if not scope.can_review(row):
            raise HTTPException(status_code=409, detail="需由另一位管理员审核有效且待审批的申请")
        row.status = "approved" if payload.decision == "approve" else "rejected"
        row.review_reason = payload.reason
        row.reviewer_id = scope.actor
        row.reviewed_by = self.principal.username
        row.reviewer_revision = scope.admins[scope.actor]
        row.updated_at = scope.now
        self._save(row, "operation_review")
        return serialize(row, scope)

    def run(self, operation_id: str, *, reconcile: bool) -> dict[str, object]:
        cluster = cluster_for_update(self.session, self.cluster_id)
        row = self._item(operation_id)
        adoption = row.action == "helm_adopt"
        scope = self._scope(cluster, row, check_snapshot=adoption or not reconcile)
        if reconcile:
            if row.status not in IN_PROGRESS:
                raise HTTPException(status_code=409, detail="仅可核对执行中或结果未知的变更")
            # Release locks before waiting on external observations.
            clusters._commit(self.session)
        else:
            if not scope.can_execute(row):
                raise HTTPException(status_code=409, detail="仅申请人可执行有效审批，请核对集群、执行状态与权限")
            row.status = "running"
            row.active_cluster_id = cluster.id
            row.updated_at = scope.now
            self._save(row, "operation_execute")
        version = row.version
        if adoption and not scope.adoption_valid(row):
            outcome = Outcome("failed", "审批、快照或所选目标已失效，未纳管")
        elif scope.bound(row) and not scope.blocked:
            outcome = self._invoke(cluster, row, reconcile, scope)
        else:
            outcome = Outcome("unknown", "集群身份、授权或方案已变化，无法核对原任务")
        return self._finish(operation_id, version, outcome, reconcile)

    def _invoke(self, cluster: KubernetesCluster, row: Operation, reconcile: bool, scope: Scope) -> Outcome:
        run = delivery.reconcile if reconcile else delivery.execute
        try:
            verified = scope.plans[row.profile_id].verified_spec if row.action == "helm" else ""
            origin = getattr(scope.plans[row.profile_id], "origin", None)
            value = run(self.settings, cluster, row.profile_id, row.profile_digest, row.id,
                        **({"verified_spec": verified} if verified else {}), **({"origin": origin} if origin else {}))
            if value.status not in {"unknown", "running", "succeeded", "failed"} or not isinstance(value.result, str):
                raise ValueError("Invalid adapter result")
            return Outcome(value.status, value.result[:1000], getattr(value, "receipt", None))
        except Exception as exc:
            logger.error("Cluster operation %s outcome unavailable (%s)", row.id, type(exc).__name__)
            return Outcome("unknown", "执行结果尚未确认，请核对原任务")

    def _finish(
        self, operation_id: str, version: int, outcome: Outcome, reconcile: bool,
    ) -> dict[str, object]:
        cluster = cluster_for_update(self.session, self.cluster_id)
        row = self._item(operation_id)
        adoption = row.action == "helm_adopt"
        try:
            scope = self._scope(cluster, row, check_snapshot=adoption)
        except HTTPException as exc:
            # A revoked requester must not leave a completed read holding the cluster.
            if adoption and exc.status_code == 403 and row.version == version and row.status in IN_PROGRESS:
                row.status, row.active_cluster_id = "failed", None
                row.updated_at = db_now(self.session)
                row.result = "当前账号已失去管理权限，未纳管"
                self._save(row, "operation_result")
            raise
        # A late observation must never override a newer or definitive result.
        if row.status not in IN_PROGRESS:
            return serialize(row, scope)
        if adoption and row.version != version:
            return serialize(row, scope)
        late = row.version != version and (row.action == "helm" or outcome.status in IN_PROGRESS)
        if late and (reconcile or outcome.receipt is None):
            return serialize(row, scope)
        now = db_now(self.session)
        if adoption:
            if scope.adoption_valid(row):
                outcome = register(self.session, row, scope.plans[row.profile_id], outcome, now)
            else:
                outcome = Outcome("failed", "审批、快照或所选目标已失效，未纳管")
        elif not scope.bound(row):
            outcome = Outcome("unknown", "集群身份或方案已变化，无法确认原任务结果")
        elif row.action == "helm":
            outcome = observe(self.session, row, scope.plans[row.profile_id], outcome, now, reconcile=reconcile)
        if late:
            # Keep a delayed POST acknowledgement, not its obsolete running state.
            clusters._commit(self.session)
            return serialize(row, scope)
        row.status = outcome.status
        row.result = outcome.result
        row.updated_at = now
        if row.status not in IN_PROGRESS:
            row.active_cluster_id = None
        self._save(row, "operation_reconcile" if reconcile else "operation_result")
        return serialize(row, scope)
