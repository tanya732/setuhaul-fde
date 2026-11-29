"""Operating time for the app, with an optional advancing snapshot clock."""
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from time import monotonic

from .config import settings


@lru_cache(maxsize=1)
def _anchor(start: str) -> tuple[datetime, float]:
    timestamp = datetime.fromisoformat(start)
    if timestamp.utcoffset() is None:
        raise ValueError("SETUHAUL_DEMO_START must include a timezone offset")
    return timestamp.astimezone(timezone.utc), monotonic()


def operating_now() -> datetime:
    start = settings().demo_start
    if not start:
        return datetime.now(timezone.utc)
    timestamp, elapsed_at_start = _anchor(start)
    return timestamp + timedelta(seconds=monotonic() - elapsed_at_start)
