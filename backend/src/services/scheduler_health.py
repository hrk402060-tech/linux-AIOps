from dataclasses import dataclass, replace
from datetime import datetime, timezone
from threading import Lock
from uuid import uuid4


@dataclass(frozen=True)
class RoundProgress:
    id: str
    started_at: datetime
    planned_count: int
    success_count: int = 0
    failed_count: int = 0
    skipped_count: int = 0
    finished_at: datetime | None = None
    last_error_at: datetime | None = None

    @property
    def pending(self) -> int:
        return self.planned_count - self.success_count - self.failed_count - self.skipped_count

    def snapshot(self, *, persisted: bool = False) -> dict[str, object]:
        if self.finished_at is None:
            status = "unknown" if persisted else "running"
        elif self.failed_count:
            status = "partial" if self.success_count else "failed"
        else:
            status = "succeeded" if self.success_count else "no_records"
        known = status != "no_records"
        return {
            "basis": "persisted" if persisted else "runtime", "status": status, "round_id": self.id,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "planned_count": self.planned_count, "skipped_count": self.skipped_count,
            "success_count": self.success_count if known else None,
            "failed_count": self.failed_count if known else None,
            "unfinished_count": self.pending if known else None,
        }


class SchedulerHealth:
    """Per-process loop health; a skipped round is not a successful collection."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._knowledge: RoundProgress | None = None
        self._save_failed = False
        self._states: dict[str, dict[str, str | None]] = {
            name: {"status": "waiting", "last_success_at": None, "last_error_at": None}
            for name in ("monitoring", "knowledge")
        }

    def record(self, name: str, *, success: bool) -> None:
        with self._lock:
            state = self._states[name]
            state["status"] = "running" if success else "error"
            state["last_success_at" if success else "last_error_at"] = datetime.now(timezone.utc).isoformat()

    def begin_knowledge_round(self, size: int) -> RoundProgress:
        with self._lock:
            self._knowledge = RoundProgress(str(uuid4()), datetime.now(timezone.utc), size)
            self._save_failed = False
            return self._knowledge

    def observe_knowledge_source(self, result: bool | None) -> RoundProgress | None:
        # A skipped source has no outcome. Publish the last observation and
        # the legacy health result in the same lock-protected snapshot.
        with self._lock:
            progress = self._knowledge
            if progress is None or not progress.pending:
                return
            state = self._states["knowledge"]
            now = datetime.now(timezone.utc)
            self._knowledge = replace(
                progress,
                success_count=progress.success_count + int(result is True),
                failed_count=progress.failed_count + int(result is False),
                skipped_count=progress.skipped_count + int(result is None),
                last_error_at=now if result is False else progress.last_error_at,
                finished_at=now if progress.pending == 1 else None,
            )
            if result is False:
                state.update(status="error", last_error_at=now.isoformat())
            if self._knowledge.finished_at and self._knowledge.success_count and not self._knowledge.failed_count:
                state.update(status="running", last_success_at=now.isoformat())
            return self._knowledge

    def record_persistence(self, progress: RoundProgress, *, failed: bool) -> None:
        with self._lock:
            if progress is self._knowledge:
                self._save_failed = failed

    def snapshot(self, *, include_knowledge_round: bool = False) -> dict[str, dict[str, object]]:
        with self._lock:
            states: dict[str, dict[str, object]] = {key: dict(value) for key, value in self._states.items()}
            if include_knowledge_round and self._knowledge is not None:
                current = self._knowledge.snapshot()
                if self._save_failed:
                    current["persistence_failed"] = True
                states["knowledge"]["round"] = current
            return states
