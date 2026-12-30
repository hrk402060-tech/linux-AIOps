from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Lock


@dataclass
class _KnowledgeRound:
    started_at: str
    pending: int
    succeeded: int = 0
    failed: int = 0
    finished_at: str | None = None

    def snapshot(self) -> dict[str, object]:
        if self.finished_at is None:
            status = "running"
        elif self.failed:
            status = "partial" if self.succeeded else "failed"
        else:
            status = "succeeded" if self.succeeded else "no_records"
        known = status != "no_records"
        return {
            "basis": "runtime", "status": status,
            "started_at": self.started_at, "finished_at": self.finished_at,
            "success_count": self.succeeded if known else None,
            "failed_count": self.failed if known else None,
            "unfinished_count": self.pending if known else None,
        }


class SchedulerHealth:
    """Per-process loop health; a skipped round is not a successful collection."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._knowledge: _KnowledgeRound | None = None
        self._states: dict[str, dict[str, str | None]] = {
            name: {"status": "waiting", "last_success_at": None, "last_error_at": None}
            for name in ("monitoring", "knowledge")
        }

    def record(self, name: str, *, success: bool) -> None:
        with self._lock:
            state = self._states[name]
            state["status"] = "running" if success else "error"
            state["last_success_at" if success else "last_error_at"] = datetime.now(timezone.utc).isoformat()

    def begin_knowledge_round(self, size: int) -> None:
        with self._lock:
            self._knowledge = _KnowledgeRound(datetime.now(timezone.utc).isoformat(), size)

    def observe_knowledge_source(self, result: bool | None) -> None:
        # A skipped source has no outcome. Publish the last observation and
        # the legacy health result in the same lock-protected snapshot.
        with self._lock:
            progress = self._knowledge
            if progress is None or not progress.pending:
                return
            progress.pending -= 1
            state = self._states["knowledge"]
            now = datetime.now(timezone.utc).isoformat()
            if result is True:
                progress.succeeded += 1
            elif result is False:
                progress.failed += 1
                state.update(status="error", last_error_at=now)
            if progress.pending == 0:
                progress.finished_at = now
                if progress.succeeded and not progress.failed:
                    state.update(status="running", last_success_at=now)

    def snapshot(self, *, include_knowledge_round: bool = False) -> dict[str, dict[str, object]]:
        with self._lock:
            states: dict[str, dict[str, object]] = {key: dict(value) for key, value in self._states.items()}
            if include_knowledge_round and self._knowledge is not None:
                states["knowledge"]["round"] = self._knowledge.snapshot()
            return states
