"""Read a host-published recovery view and leave one audited intent for local review."""
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import stat
import sys
from typing import Annotated, Iterator, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.models.cmdb import CmdbChangeAudit

ROOT = Path("/run/ops-maintenance")
TTL = timedelta(minutes=30)
Id = Annotated[str, Field(pattern="^[a-f0-9]{32}$")]
logger = logging.getLogger(__name__)


class Unconfigured(Exception):
    """No maintenance mounts on this installation."""


class Conflict(Exception):
    """The selected target is no longer current or another request is in flight."""


def utc(value: str) -> datetime:
    when = datetime.fromisoformat(value)
    if when.utcoffset() != timedelta(0):
        raise ValueError("UTC timestamp required")
    return when


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Point(Strict):
    id: Id
    created_at: str = Field(max_length=40)
    tables: int = Field(ge=1, le=100000)
    rows: int = Field(ge=0, le=2**53 - 1)

    @field_validator("created_at")
    @classmethod
    def timestamp(cls, value: str) -> str:
        utc(value)
        return value


class Intent(Strict):
    action: Literal["backup", "restore", "switch", "revert"]
    target: Id | None
    revision: Id

    @model_validator(mode="after")
    def check_target(self) -> "Intent":
        if (self.action == "backup") != (self.target is None):
            raise ValueError("invalid target")
        return self


class Submission(Intent):
    confirmation: str = Field(max_length=32)

    @model_validator(mode="after")
    def check_confirmation(self) -> "Submission":
        if self.confirmation != (self.target or "backup"):
            raise ValueError("invalid confirmation")
        return self


class Pending(Intent):
    actor: str = Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")
    requested_at: str = Field(max_length=40)


class View(Strict):
    revision: Id
    phase: Literal["ready", "prepared", "switched", "detached", "failed"]
    points: list[Point] = Field(max_length=512)
    candidate: Id | None
    previous: Id | None

    @model_validator(mode="after")
    def check_state(self) -> "View":
        if len({p.id for p in self.points}) != len(self.points):
            raise ValueError("duplicate point")
        if self.phase in ("ready", "prepared", "switched") and (
            (self.candidate is not None) != (self.phase == "prepared")
            or (self.previous is not None) != (self.phase == "switched")
        ):
            raise ValueError("unexpected active database")
        return self

    def accepts(self, intent: Intent) -> bool:
        if intent.revision != self.revision:
            return False
        if intent.action == "backup":
            return self.phase in ("ready", "switched")
        if intent.action == "restore":
            return self.phase == "ready" and any(p.id == intent.target for p in self.points)
        if intent.action == "switch":
            return self.phase == "prepared" and intent.target == self.candidate
        return self.phase == "switched" and intent.target == self.previous


def unique(items: list[tuple[str, object]]) -> dict:
    if len(items) != len(dict(items)):
        raise ValueError("duplicate field")
    return dict(items)


def read(directory: int, filename: str, limit: int) -> object:
    fd = os.open(filename, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
    with os.fdopen(fd, "rb") as f:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or not 0 < meta.st_size <= limit:
            raise ValueError("unsafe file")
        data = f.read(limit + 1)
        if len(data) != meta.st_size:
            raise ValueError("concurrent modification")
    return json.loads(data.decode("utf-8"), object_pairs_hook=unique)


@contextmanager
def locked() -> Iterator[tuple[int, int]]:
    if sys.platform != "linux":
        raise Unconfigured
    import fcntl

    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    with ExitStack() as stack:
        try:
            root = os.open(ROOT, flags)
        except FileNotFoundError as exc:
            raise Unconfigured from exc
        stack.callback(os.close, root)
        inbox = os.open("inbox", flags, dir_fd=root)
        stack.callback(os.close, inbox)
        view = os.open("view", flags, dir_fd=root)
        stack.callback(os.close, view)
        try:
            fcntl.flock(inbox, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Conflict from exc
        yield inbox, view


def audit(session: Session, actor: AuthPrincipal, intent: Pending) -> None:
    session.add(CmdbChangeAudit(
        entity_type="platform_maintenance", entity_id=intent.revision, action="request",
        trace_id=str(uuid4()), operator_user_id=actor.user_id, operator_username=actor.username,
        before_snapshot=None, after_snapshot=intent.model_dump(exclude={"actor"}),
    ))
    try:
        session.commit()
    except SQLAlchemyError as exc:
        session.rollback()
        logger.error("Cannot audit recovery request: %s", type(exc).__name__)
        raise


def publish(inbox: int, intent: Pending, session: Session, actor: AuthPrincipal) -> None:
    tmp = ".request-" + uuid4().hex
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=inbox)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(intent.model_dump_json().encode())
            out.flush()
            os.fsync(out.fileno())
        # A crash must never leave an actionable request with no audit of the intent.
        audit(session, actor, intent)
        try:
            os.link(tmp, "request.json", src_dir_fd=inbox, dst_dir_fd=inbox, follow_symlinks=False)
        except FileExistsError as exc:
            raise Conflict from exc
    finally:
        os.unlink(tmp, dir_fd=inbox)
    os.fsync(inbox)


def recovery(session: Session, actor: AuthPrincipal, submission: Submission | None = None) -> dict:
    with locked() as (inbox, view):
        status = View.model_validate(read(view, "status.json", 256 * 1024))
        try:
            pending = Pending.model_validate(read(inbox, "request.json", 4096))
        except FileNotFoundError:
            pending = None
        now = datetime.now(timezone.utc)
        if pending and (not status.accepts(pending) or not timedelta(0) <= now - utc(pending.requested_at) < TTL):
            raise Conflict
        if submission:
            if pending or not status.accepts(submission):
                raise Conflict
            pending = Pending(action=submission.action, target=submission.target, revision=submission.revision,
                              actor=actor.username, requested_at=now.isoformat())
            publish(inbox, pending, session, actor)
        requested = pending.model_dump(include={"action", "target"}) if pending else None
        return {**status.model_dump(), "requested": requested}
