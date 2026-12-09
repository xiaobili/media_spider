"""UTC time helpers.

Database timestamps are ISO 8601 TEXT with millisecond precision, always UTC
and always ending in ``Z``. File mtimes use epoch milliseconds.
"""

import time
from datetime import UTC, datetime


def utc_now() -> datetime:
    return datetime.now(tz=UTC)


def to_iso(moment: datetime | None = None) -> str:
    value = moment or utc_now()
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def utc_now_iso() -> str:
    return to_iso()


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def ms_to_iso(epoch_ms: int) -> str:
    return to_iso(datetime.fromtimestamp(epoch_ms / 1000, tz=UTC))


def now_ms() -> int:
    return time.time_ns() // 1_000_000
