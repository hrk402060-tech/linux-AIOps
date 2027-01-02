"""Reversible changes to platform metadata only; no remote execution."""
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import event, inspect, select, update
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapper
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.models.asset import Asset, AssetLifecycleStatus
from src.models.auth import User
from src.models.cmdb import CmdbChangeAudit
from src.models.platform_setting import PlatformSetting
from src.schemas.automation_workflows import Batch, Run, Step, Target, Workflow
from src.services import asset_access

REVISION = "automation.asset-revision."


class WorkflowConflict(Exception):
    """The requested transition is unavailable for the current revision."""


@event.listens_for(Asset, "after_update")
def rotate_management_revision(mapper: Mapper[Asset], connection: Connection, row: Asset) -> None:
    # Runtime monitoring updates last_checked_at/status; those must not invalidate
    # a change receipt. Rotate only registered management revisions in this transaction.
    changes = inspect(row).attrs
    managed = ("group_name", "name", "host", "ssh_port", "lifecycle_status", "credential_id", "environment", "labels")
    if any(changes[key].history.has_changes() for key in managed):
        connection.execute(update(PlatformSetting).where(
            PlatformSetting.key == REVISION + row.id,
        ).values(value=str(uuid4()), updated_by="asset"))


def register(db: Session, step: Step) -> None:
    assets(db, step, lock=True)
    keys = {REVISION + key for key in step.asset_ids}
    existing = set(db.scalars(select(PlatformSetting.key).where(PlatformSetting.key.in_(keys))))
    for key in sorted(keys - existing):
        db.add(PlatformSetting(key=key, value=str(uuid4()), updated_by="asset"))


def authorize(db: Session, actor: AuthPrincipal, step: Step) -> None:
    if actor.auth_type != "session" or actor.role != "admin" or not actor.user_id:
        raise HTTPException(403, "批量分组需要管理员登录会话")
    user = db.get(User, actor.user_id, populate_existing=True)
    if (not user or user.username != actor.username or not user.enabled or user.role != "admin"
            or user.must_change_password or actor.must_change_password):
        raise HTTPException(403, "批量分组权限已变更")
    asset_access.require_assets(db, actor, step.asset_ids)


def assets(db: Session, step: Step, *, lock: bool) -> list[Asset]:
    query = select(Asset).where(Asset.id.in_(step.asset_ids)).order_by(Asset.id)
    rows = db.scalars((query.with_for_update() if lock else query).execution_options(populate_existing=True))
    by_id = {row.id: row for row in rows if row.lifecycle_status == AssetLifecycleStatus.ENABLED}
    if len(by_id) != len(step.asset_ids):
        raise WorkflowConflict("部分目标不存在或已停用，整批未修改")
    return [by_id[key] for key in step.asset_ids]


def snapshot(db: Session, rows: list[Asset]) -> list[Target]:
    keys = [REVISION + row.id for row in rows]
    versions = dict(db.execute(select(PlatformSetting.key, PlatformSetting.value).where(
        PlatformSetting.key.in_(keys),
    )).all())
    if len(versions) != len(rows) or any(not value for value in versions.values()):
        raise WorkflowConflict("资产版本不可核对，请人工检查分组")
    return [Target(id=row.id, host=row.host, name=row.name, group_name=row.group_name,
                   revision=versions[REVISION + row.id]) for row in rows]


def preview(db: Session, item: Workflow) -> list[Target]:
    step = next((s for s in item.steps if s.kind == "asset_group"), None)
    if not step:
        raise WorkflowConflict("该流程没有分组任务")
    return snapshot(db, assets(db, step, lock=False))


def change(db: Session, row: Asset, group: str, actor: AuthPrincipal, item: Workflow, run: Run, action: str) -> None:
    if row.group_name == group:
        return
    before = {"name": row.name, "group_name": row.group_name}
    row.group_name = group
    row.updated_at = datetime.now(timezone.utc)
    after = {"name": row.name, "group_name": row.group_name}
    db.add(CmdbChangeAudit(
        id=str(uuid4()), entity_type="asset", entity_id=row.id, action=action,
        operator_user_id=actor.user_id, operator_username=actor.username, trace_id=str(item.id),
        before_snapshot={**before, "run": run.number}, after_snapshot={**after, "run": run.number},
    ))


def apply(db: Session, item: Workflow, run: Run, actor: AuthPrincipal, step: Step, expected: list[Target]) -> None:
    rows = assets(db, step, lock=True)
    before = snapshot(db, rows)
    if before != expected or not step.group_name or run.batch:
        raise WorkflowConflict("资产已变更，请刷新预览并重新核对；整批未修改")
    for row in rows:
        change(db, row, step.group_name, actor, item, run, "workflow_group")
    # A following automatic check may fail in this same transaction. The session
    # has autoflush disabled; the locked re-read must see these changes first.
    db.flush()
    run.batch = Batch(before=before, after=snapshot(db, rows), actor=actor.username, at=datetime.now(timezone.utc))


def revert(db: Session, item: Workflow, run: Run, actor: AuthPrincipal) -> None:
    batch = run.batch
    if not batch or batch.status != "applied":
        return
    step = next(s for s in item.steps if s.kind == "asset_group")
    batch.reverted_by, batch.reverted_at = actor.username, datetime.now(timezone.utc)
    try:
        rows = assets(db, step, lock=True)
        actual = snapshot(db, rows)
    except WorkflowConflict:
        batch.status = "conflict"
        return
    if actual != batch.after:
        batch.status = "conflict"
        return
    for row, old in zip(rows, batch.before, strict=True):
        change(db, row, old.group_name, actor, item, run, "workflow_group_rollback")
    batch.status = "rolled_back"
