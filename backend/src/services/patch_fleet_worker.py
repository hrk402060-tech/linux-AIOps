"""Execute only a claimed wave. Never resume a write after worker loss."""
from dataclasses import dataclass
from datetime import datetime
import logging
from typing import cast

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from src.auth import AuthPrincipal
from src.config import Settings
from src.models.auth import AuthSession, User
from src.services import auth_policy, patch_batches, patch_fleets as fleets
from src.services.crypto import CredentialVault
from src.services.patch_batch_targets import Batch
from src.services.patch_fleets import Fleet, Host

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Authority:
    actor: AuthPrincipal
    session_id: str
    revision: int
    settings: Settings
    vault: CredentialVault

    def verify(self, db: Session) -> None:
        login = db.scalar(select(AuthSession).where(
            AuthSession.id == self.session_id, AuthSession.user_id == self.actor.user_id,
            AuthSession.revoked_at.is_(None), AuthSession.expires_at > fleets.now(),
        ).execution_options(populate_existing=True))
        user = db.get(User, self.actor.user_id, populate_existing=True)
        if (not user or user.role != "admin" or user.username != self.actor.username or not user.enabled
                or user.must_change_password or user.access_revision != self.revision or not login
                or not auth_policy.session_is_valid(db, self.settings, login)):
            raise HTTPException(403, "会话或授权已变化，已停止后续主机")


def _plan(auth: Authority, host: Host, fleet: Fleet, result: dict[str, object]) -> None:
    sealed, nonce = auth.vault.encrypt(str(result["plan_id"]), fleet.id, host.asset_id)
    host.protected_plan = nonce.hex() + sealed.hex()
    host.packages = cast(list[dict[str, str]], result["packages"])
    expires = datetime.fromisoformat(str(result["expires_at"]))
    fleet.expires_at = min(expires, fleet.expires_at) if fleet.expires_at else expires


def _apply(db: Session, auth: Authority, fleet: Fleet, host: Host, reason: str) -> None:
    writing = fleet.state == "running"

    def guard(batch: Batch) -> None:
        auth.verify(db)
        if (fleet.version != fleets.fetch(db, fleet.id).version or fleets.identity(batch) != host.identity
                or fleet.stalled() or (writing and (not fleet.expires_at or fleets.now() >= fleet.expires_at))):
            raise HTTPException(409, "预检过期或目标已变化，请核对操作记录")

    auth.verify(db)
    token = None
    if writing:
        raw = bytes.fromhex(host.protected_plan)
        token = auth.vault.decrypt(raw[12:], raw[:12], fleet.id, host.asset_id, auth.vault.key_version)
    result = patch_batches.run(
        db, auth.vault, auth.actor, host.ids, host.receipt if fleet.rollback else None,
        token, reason, fleet_id=fleet.id, guard=guard,
    )
    if not writing:
        _plan(auth, host, fleet, result)
        return
    host.receipt, host.protected_plan = str(result["receipt"]), ""
    host.state = "rolled_back" if fleet.rollback else "applied"
    host.observed = cast(dict[str, tuple[str, str]], result["observed"])


def _stop(db: Session, auth: Authority, fleet: Fleet, error: Exception) -> None:
    db.rollback()
    detail = str(error.detail) if isinstance(error, HTTPException) else "批次处理失败，请核对记录"
    # A dispatch may have committed even if the fleet status write failed.
    uncertain = fleet.state == "running" and (
        not isinstance(error, HTTPException) or error.status_code >= 500 or "未核实" in detail
    )
    if uncertain:
        fleet.issue = "执行结果未核实，请核对每台主机的事务和版本后复扫，禁止重试"
        fleet.state = "uncertain"
        if fleet.current is not None:
            fleet.hosts[fleet.current].state = "uncertain"
    else:
        fleet.issue, fleet.state = detail, "blocked"
    fleets.save(db, fleet, auth.actor, "stop", fleet.issue)


def _run(db: Session, auth: Authority, fleet: Fleet, reason: str) -> None:
    for index in fleet.wave:
        fleet.current = index
        fleets.save(db, fleet, auth.actor, "begin_host")
        try:
            _apply(db, auth, fleet, fleet.hosts[index], reason)
        except Exception as exc:
            log.warning("Patch wave stopped %s host %s (%s)", fleet.id, index, type(exc).__name__)
            _stop(db, auth, fleet, exc)
            return
        fleets.save(db, fleet, auth.actor, "finish_host")
    fleet.current = None
    if fleet.state == "checking":
        fleet.state = "ready"
    else:
        fleet.wave = fleet.next_wave()
        fleet.expires_at = None
        fleet.state = "pending" if fleet.wave else ("rolled_back" if fleet.rollback else "complete")
    fleets.save(db, fleet, auth.actor, "finish_wave")


def work(factory: sessionmaker[Session], auth: Authority, uid: str, version: int, reason: str) -> None:
    try:
        with factory() as db:
            fleet = fleets.fetch(db, uid, write=True)
            if fleet.version == version and fleet.state in fleets.ACTIVE and not fleet.stalled():
                _run(db, auth, fleet, reason)
    except (SQLAlchemyError, HTTPException, ValueError) as exc:
        log.error("Patch fleet %s interrupted; do not replay (%s)", uid, type(exc).__name__)
