"""Validate independently approved, offline continuity receipts for the current cluster."""
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import re
from typing import Literal

from pydantic import Field

from src.services.kubernetes_cold_inventory import Contract, Digest
from src.services.kubernetes_cold_media import read_small

STAGES = {
    "target": "目标集群", "backup": "备份来源", "restore": "资源还原", "volumes": "持久卷",
    "workloads": "工作负载", "read_write": "业务读写", "handover": "交接",
}


class Step(Contract):
    key: str
    label: str = Field(max_length=160)
    detail: str = Field(max_length=1024)
    status: Literal["pending", "verified"]
    checked_at: str | None


class Report(Contract):
    mode: Literal["rebuild", "migration"]
    cluster_id: str
    cluster_revision: int = Field(ge=1)
    manifest_sha256: Digest
    status: Literal["partial", "verified"]
    completed_at: str | None
    steps: list[Step] = Field(min_length=7, max_length=7)


def _instant(raw: str | None) -> datetime:
    if not raw or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)", raw):
        raise ValueError("expected UTC")
    value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if value > datetime.now(timezone.utc):
        raise ValueError("future evidence")
    return value


def _steps(report: Report) -> list[dict[str, str | None]]:
    previous = None
    pending = False
    public = []
    for key, row in zip(STAGES, report.steps, strict=True):
        if key != row.key:
            raise ValueError("wrong step")
        if row.status == "pending":
            pending = True
            if row.checked_at is not None:
                raise ValueError("pending with timestamp")
        else:
            checked = _instant(row.checked_at)
            if pending or (previous and checked < previous):
                raise ValueError("invalid step sequence")
            previous = checked
        public.append({"key": key, "label": STAGES[key], "status": row.status,
                       "detail": "已核验" if row.status == "verified" else "待核验", "checked_at": row.checked_at})
    if pending:
        if report.status != "partial" or report.completed_at is not None:
            raise ValueError("incomplete report")
    elif report.status != "verified" or not previous or _instant(report.completed_at) < previous:
        raise ValueError("missing final confirmation")
    return public


def _pins(path: Path) -> tuple[str, str]:
    return (read_small(path / "manifest.sha256", 68).decode("ascii").strip(),
            read_small(path / "report.sha256", 68).decode("ascii").strip())


def _read(root: Path, cluster_id: str, revision: int, mode: str) -> dict[str, object]:
    try:
        folder = root / cluster_id / ".continuity" / mode
        if not root.is_absolute() or not folder.is_relative_to(root) or folder.resolve() != folder:
            raise ValueError("invalid location")
        if not folder.exists():
            return {"status": "not_configured", "steps": []}
        pins = _pins(folder)
        raw = read_small(folder / "report.json", 32768)
        if sha256(raw).hexdigest() != pins[1] or pins != _pins(folder):
            raise ValueError("unapproved report")
        report = Report.parse(raw)
        if (report.cluster_id != cluster_id or report.cluster_revision != revision
                or report.mode != mode or report.manifest_sha256 != pins[0]):
            raise ValueError("report identity mismatch")
        return {"status": report.status, "steps": _steps(report)}
    except (OSError, ValueError, RuntimeError, RecursionError, OverflowError):
        return {"status": "error", "steps": [], "reason": "回执无效，请核对集群修订、摘要与步骤时间"}


def status(root: str, cluster_id: str, revision: int) -> dict[str, object]:
    reports = {name: _read(Path(root), cluster_id, revision, name) for name in ("rebuild", "migration")}
    states = {item["status"] for item in reports.values()}
    if "error" in states:
        state = "error"
    elif states == {"verified"}:
        state = "verified"
    elif states == {"not_configured"}:
        state = "not_configured"
    else:
        state = "partial"
    return {"status": state, **reports}
