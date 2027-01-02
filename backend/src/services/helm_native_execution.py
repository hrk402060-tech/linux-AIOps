"""Do remote validation outside database locks. Acquire the existing cluster fence just before Helm writes."""
from contextlib import contextmanager
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from typing import Iterator

from fastapi import HTTPException
from sqlalchemy import select

from src.models.kubernetes_operation import KubernetesOperation as Operation
from src.services.helm_native_catalog import Change
from src.services.helm_native_cli import Helm
from src.services.helm_native_plan import Plan, confirmed, digest, prepare
from src.services.helm_native_store import Store, details, display
from src.services.kubernetes_delivery_types import Blocked
from src.services.kubernetes_helm_approvals import cluster_for_update
from src.services.kubernetes_overview_jobs import db_now

logger = logging.getLogger(__name__)
_SLOTS = BoundedSemaphore(3)


@contextmanager
def client(store: Store, target_id: str, *, write: bool = False) -> Iterator[Helm]:
    target = store.target(target_id)
    store.session.rollback()
    if write and not target.writable:
        raise Blocked("当前目标仅允许读取和预检")
    if not _SLOTS.acquire(blocking=False):
        raise HTTPException(429, "Helm 核验繁忙，请稍后重试")
    try:
        with TemporaryDirectory(prefix="native-helm-") as tmp:
            cli = Helm(store.settings, target, Path(tmp))
            cli.connect()
            yield cli
    finally:
        _SLOTS.release()


def state(store: Store, target_id: str) -> Plan:
    store.target(target_id)
    store.authorized(write=False)
    with client(store, target_id) as cli:
        history = cli.history()
        return {"history": [{k: v for k, v in row.items() if k != "description"} for row in history]}


def build(store: Store, cli: Helm, change: Change) -> Plan:
    records = store.verified(cli.target)
    store.session.rollback()
    plan = prepare(cli, change, records)
    plan.update(identity=store.identity(cli.target), policy=cli.policy.digest)
    return plan


def inspect(store: Store, change: Change, *, apply: bool = False) -> Plan:
    cluster, _, _ = store.authorized(write=apply)
    if change.expected_revision != cluster.revision:
        raise Blocked("集群修订已变化，请刷新")
    with client(store, change.target, write=apply) as cli:
        return build(store, cli, change)


def lock_order(store: Store, key: str, confirmation: str | None) -> Operation:
    cluster_for_update(store.session, store.cluster_id)
    row = store.item(key)
    store.authorized(row, write=confirmation is not None)
    if confirmation is None:
        if row.status not in {"running", "unknown"}:
            raise Blocked("仅允许核对执行中或结果未知的工单")
    else:
        plan = details(row)
        if (row.status != "approved" or row.requester_id != store.principal.user_id or not row.reviewer_id
                or row.requester_id == row.reviewer_id or confirmation != f"{plan['namespace']}/{plan['release']}"):
            raise Blocked("仅申请人可确认已批准的目标")
        if store.session.scalar(select(Operation.id).where(Operation.active_cluster_id == row.cluster_id)):
            raise Blocked("当前集群仍有未完成的变更")
    return row


def begin(store: Store, key: str, confirmation: str, cli: Helm, plan: Plan) -> None:
    row = lock_order(store, key, confirmation)
    fresh = Helm(store.settings, store.target(row.profile_id), cli.folder)
    if digest(plan) != row.profile_digest or fresh.binding != cli.binding:
        raise Blocked("审批后的清单、发布或受信范围发生变化，请重新预检")
    row.active_cluster_id, row.status, row.updated_at = row.cluster_id, "running", db_now(store.session)
    store._save(row, "helm_cli_execute")


def finish(store: Store, key: str, ok: bool) -> Plan:
    cluster_for_update(store.session, store.cluster_id)
    row = store.item(key)
    if row.status in {"running", "unknown"}:
        row.status, row.updated_at = "succeeded" if ok else "unknown", db_now(store.session)
        if ok:
            row.active_cluster_id = None
        row.result = "已核对 Helm 发布状态" if ok else "尚未确认结果，请核对本工单，勿重复执行"
        store._save(row, "helm_cli_result")
    return display(row, str(store.principal.user_id))


def execute(store: Store, key: str, confirmation: str | None) -> Plan:
    row = lock_order(store, key, confirmation)
    plan, change = details(row), store.inputs(row)
    with client(store, change.target, write=confirmation is not None) as cli:
        if plan["binding"] != cli.binding:
            raise Blocked("受信配置或执行身份已变化")
        if confirmation is not None:
            begin(store, key, confirmation, cli, build(store, cli, change))
        try:
            if confirmation is not None:
                cli.write(change, plan["manifest_digest"], key)
            ok = confirmed(cli, plan, key)
        except Exception as exc:
            logger.warning("Helm outcome unavailable for %s (%s)", key, type(exc).__name__)
            ok = False
        return finish(store, key, ok)
