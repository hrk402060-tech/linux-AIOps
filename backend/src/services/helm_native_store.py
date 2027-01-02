"""Native Helm shares the existing cluster-wide mutex and audit trail; no plaintext values in rows."""
from base64 import b64decode, b64encode
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import func, select

from src.models.kubernetes_cluster import KubernetesCluster
from src.models.kubernetes_operation import KubernetesOperation as Operation
from src.services.crypto import CredentialVault
from src.services.helm_native_catalog import Change, Target, catalog
from src.services.helm_native_plan import Plan, digest
from src.services.kubernetes_delivery_flux_plan import UID
from src.services.kubernetes_delivery_types import Blocked
from src.services.kubernetes_helm_approvals import cluster_for_update
from src.services.kubernetes_operations import Operations, Reason, Review
from src.services.kubernetes_operations_policy import _readiness, active_admins
from src.services.kubernetes_overview_jobs import db_now, utc


class Application(Change):
    request_id: UID
    reason: Reason
    preview: str = Field(pattern=r"^[a-f0-9]{64}$")


def details(row: Operation) -> Plan:
    return json.loads(row.summary)["plan"]


def display(row: Operation, actor: str) -> Plan:
    expired = row.status in {"pending", "approved"} and utc(row.expires_at) <= datetime.now(timezone.utc)
    return dict(id=row.id, plan=details(row), requested_by=row.requested_by, reviewed_by=row.reviewed_by,
                status="expired" if expired else row.status, reason=row.reason, review_reason=row.review_reason,
                result=row.result, created_at=row.created_at, expires_at=row.expires_at,
                can_review=not expired and row.status == "pending" and row.requester_id != actor,
                can_execute=not expired and row.status == "approved" and row.requester_id == actor,
                can_reconcile=row.status in {"unknown", "running"})


@dataclass
class Store(Operations):
    vault: CredentialVault

    def targets(self) -> dict[str, Target]:
        cluster = self.session.get(KubernetesCluster, self.cluster_id)
        if not cluster:
            raise HTTPException(404, "集群不存在")
        return catalog(self.settings, cluster)

    def target(self, target_id: str) -> Target:
        target = self.targets().get(target_id)
        if not target:
            raise HTTPException(404, "没有匹配的受信 Helm 目标")
        return target

    def item(self, key: str) -> Operation:
        row = self.session.scalar(select(Operation).where(
            Operation.cluster_id == self.cluster_id, Operation.action == "helm_cli", Operation.id == key,
        ).with_for_update().execution_options(populate_existing=True))
        if not row:
            raise HTTPException(404, "Helm 工单不存在")
        return row

    def authorized(self, row: Operation | None = None, *, write: bool = True) -> tuple[KubernetesCluster, str, int]:
        cluster = cluster_for_update(self.session, self.cluster_id)
        actor = str(self.principal.user_id)
        ids = {actor}
        if row:
            ids.update(user for user in (row.requester_id, row.reviewer_id) if user)
        now = db_now(self.session)
        admins = active_admins(self.session, ids, now, lock=True)
        if actor not in admins:
            raise HTTPException(403, "当前账号已失去管理权限")
        policy, reason = _readiness(self.session, cluster, self.settings, write)
        if reason:
            raise Blocked(reason)
        if row and (row.cluster_revision != cluster.revision or row.credential_revision != cluster.credential_revision
                    or row.policy_digest != policy or digest(details(row)) != row.profile_digest):
            raise Blocked("集群或审批范围已改变")
        if row and write and (utc(row.expires_at) <= now or admins.get(row.requester_id) != row.requester_revision
                              or (row.reviewer_id and admins.get(row.reviewer_id) != row.reviewer_revision)):
            raise Blocked("工单已过期或参与人权限已改变")
        if row and write and not self.target(row.profile_id).writable:
            raise Blocked("当前目标已撤销执行授权")
        return cluster, policy, admins[actor]

    def verified(self, target: Target) -> dict[int, tuple[str, Plan]]:
        rows = self.session.scalars(select(Operation).where(
            Operation.cluster_id == self.cluster_id, Operation.action == "helm_cli", Operation.profile_id == target.id,
            Operation.status == "succeeded",
        ).order_by(Operation.updated_at.desc(), Operation.created_at.desc()).limit(100))
        records = {}
        for row in rows:
            plan = details(row)
            if plan["mode"] == "uninstall" or digest(plan) != row.profile_digest:
                break
            if plan.get("identity") != self.identity(target):
                break
            records[plan["current_revision"] + 1] = (row.id, plan)
            if plan["mode"] == "install":
                break
        return records

    def identity(self, target: Target) -> str:
        return digest([self.cluster_id, target.endpoint, target.identity, target.namespace_uid,
                       target.namespace, target.release, target.chart])

    def orders(self, offset: int, limit: int) -> Plan:
        query = select(Operation).where(Operation.action == "helm_cli", Operation.cluster_id == self.cluster_id)
        total = self.session.scalar(select(func.count()).select_from(query.subquery()))
        rows = list(self.session.scalars(query.order_by(Operation.created_at.desc(), Operation.id.desc())
                                         .offset(offset).limit(limit)))
        items = [display(row, str(self.principal.user_id)) for row in rows]
        candidates = [(row, item) for row, item in zip(rows, items) if item["can_review"] or item["can_execute"]]
        if candidates:
            targets = self.targets()
            participants = {u for row, _ in candidates for u in (row.requester_id, row.reviewer_id) if u}
            admins = active_admins(self.session, participants, db_now(self.session))
            busy = self.session.scalar(select(Operation.id).where(Operation.active_cluster_id == self.cluster_id))
            cluster = self.session.get(KubernetesCluster, self.cluster_id)
            policy, blocked = _readiness(self.session, cluster, self.settings, True)
            for row, item in candidates:
                target = targets.get(row.profile_id)
                if (blocked or not target or not target.writable or row.cluster_revision != cluster.revision
                        or row.credential_revision != cluster.credential_revision or row.policy_digest != policy
                        or admins.get(row.requester_id) != row.requester_revision
                        or (row.reviewer_id and admins.get(row.reviewer_id) != row.reviewer_revision)):
                    item.update(can_review=False, can_execute=False, result=blocked or "目标或审批权限已变化")
                elif busy and item["can_execute"]:
                    item.update(can_execute=False, result="集群仍有未完成的变更")
        return {"total": total, "items": items}

    def replay(self, body: Application) -> Plan | None:
        row = self.session.scalar(select(Operation).where(
            Operation.cluster_id == self.cluster_id, Operation.requester_id == self.principal.user_id,
            Operation.request_id == body.request_id,
        ))
        if not row:
            return None
        if (row.action != "helm_cli" or row.profile_digest != body.preview or row.reason != body.reason
                or row.profile_id != body.target or row.cluster_revision != body.expected_revision
                or self.inputs(row) != Change.model_validate(body.model_dump(include=set(Change.model_fields)))):
            raise Blocked("请求编号已用于其他变更")
        return display(row, str(self.principal.user_id))

    def inputs(self, row: Operation) -> Change:
        doc = json.loads(row.summary)
        raw = self.vault.decrypt(b64decode(doc["cipher"]), b64decode(doc["nonce"]), row.id, "helm_cli", doc["key"])
        return Change.model_validate_json(raw)

    def register(self, body: Application, plan: Plan) -> Plan:
        cluster, policy, revision = self.authorized()
        previous = self.replay(body)
        if previous:
            return previous
        if body.preview != digest(plan) or body.expected_revision != cluster.revision:
            raise Blocked("集群、资源、values 或发布状态已变化，请重新预检")
        key = str(uuid4())
        raw = body.model_dump_json(include=set(Change.model_fields))
        cipher, nonce = self.vault.encrypt(raw, key, "helm_cli")
        summary = json.dumps(dict(plan=plan, cipher=b64encode(cipher).decode(), nonce=b64encode(nonce).decode(),
                                  key=self.vault.key_version))
        now = db_now(self.session)
        row = Operation(
            id=key, action="helm_cli", cluster_id=self.cluster_id, request_id=body.request_id, status="pending",
            policy_digest=policy, cluster_revision=cluster.revision, credential_revision=cluster.credential_revision,
            profile_id=body.target, profile_digest=body.preview, label=body.mode, summary=summary,
            requester_id=self.principal.user_id, requested_by=self.principal.username, requester_revision=revision,
            reason=body.reason, created_at=now, updated_at=now, expires_at=now + timedelta(minutes=30),
        )
        self.session.add(row)
        self._save(row, "helm_cli_submit")
        return display(row, str(self.principal.user_id))

    def decide(self, key: str, body: Review) -> Plan:
        cluster_for_update(self.session, self.cluster_id)
        row = self.item(key)
        _, _, revision = self.authorized(row)
        if row.requester_id == self.principal.user_id or row.status != "pending":
            raise Blocked("仅另一位管理员可审批待审工单")
        row.reviewer_id, row.reviewed_by = self.principal.user_id, self.principal.username
        row.reviewer_revision, row.review_reason = revision, body.reason
        row.status = "approved" if body.decision == "approve" else "rejected"
        row.updated_at = db_now(self.session)
        self._save(row, "helm_cli_review")
        return display(row, str(self.principal.user_id))
