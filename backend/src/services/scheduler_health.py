from datetime import datetime, timezone
from threading import Lock


class SchedulerHealth:
    """Per-process loop health; a skipped round is not a successful collection."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._states: dict[str, dict[str, str | None]] = {
            name: {"status": "waiting", "last_success_at": None, "last_error_at": None}
            for name in ("monitoring", "knowledge")
        }

    def record(self, name: str, *, success: bool) -> None:
        with self._lock:
            state = self._states[name]
            state["status"] = "running" if success else "error"
            state["last_success_at" if success else "last_error_at"] = datetime.now(timezone.utc).isoformat()

    def snapshot(self) -> dict[str, dict[str, str | None]]:
        with self._lock:
            return {key: value.copy() for key, value in self._states.items()}
