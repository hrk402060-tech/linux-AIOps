"""Compare a single version inside the same lock as the channel write."""
from datetime import datetime, timedelta, timezone

from src.services.settings_repository import SettingsConflictError


def check(current: str, expected: str | None) -> None:
    if not expected or not expected.strip():
        raise SettingsConflictError("缺少配置版本，请刷新页面后重新编辑")
    if expected.strip() not in (current, f'"{current}"'):
        raise SettingsConflictError("配置已被其他管理员修改，请刷新后重新编辑")


def utc(stamp: datetime) -> datetime:
    return stamp.astimezone(timezone.utc) if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def smtp_revision(updated: datetime | None) -> str:
    return "smtp-" + utc(updated).strftime("%Y%m%d%H%M%S%f") if updated else "smtp-initial"


def next_timestamp(now: datetime, previous: datetime | None) -> datetime:
    # Coarse or regressing clocks must not allow the previous version to be reused.
    return max(utc(now), utc(previous) + timedelta(microseconds=1)) if previous else utc(now)
