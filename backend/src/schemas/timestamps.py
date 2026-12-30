from datetime import datetime, timezone
from typing import Annotated

from pydantic import AfterValidator


def _restore_utc(value: datetime) -> datetime:
    # SQLite drops the offset. Only apply to response fields stored as UTC.
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


StoredUtcTime = Annotated[datetime, AfterValidator(_restore_utc)]
