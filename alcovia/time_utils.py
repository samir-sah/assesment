"""Date parsing and the assignment's dataset-backed clock."""

from dataclasses import dataclass
from datetime import date, datetime, timezone
import re
from zoneinfo import ZoneInfo


_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_DAY_FIRST = re.compile(r"[0-9]{2}/[0-9]{2}/[0-9]{4}")
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}"
    r"(?::[0-9]{2}(?:\.[0-9]{1,6})?)?"
    r"(?P<offset>Z|[+-](?:0[0-9]|1[0-4]):[0-5][0-9])?"
)


def parse_date(value: str, *, stored: bool = False) -> date:
    """Parse ISO dates, plus the dataset's day/month/year format when stored."""
    if not isinstance(value, str):
        raise ValueError("Expected a date")
    if _DATE.fullmatch(value):
        return date.fromisoformat(value)
    # Three legacy rows in progress_logs.json (L006, L023, L042) use DD/MM/YYYY.
    # We accept that only for stored data, never for incoming API query args.
    if stored and _DAY_FIRST.fullmatch(value):
        return datetime.strptime(value, "%d/%m/%Y").date()
    raise ValueError("Invalid date")


def parse_timestamp(value: str, *, local_zone: ZoneInfo | None = None) -> datetime:
    """Parse an explicit offset, or an unambiguous local time in the given zone."""
    match = _TIMESTAMP.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError("Invalid timestamp")
    offset = match.group("offset")
    # Reject "-00:00" (unknown offset per RFC 3339) and out-of-range offsets like +14:30.
    if offset == "-00:00" or (offset and offset[1:3] == "14" and offset[4:] != "00"):
        raise ValueError("Invalid timestamp offset")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is not None:
        return parsed
    # Caller-provided timestamps must always specify an offset so we never guess a timezone.
    if local_zone is None:
        raise ValueError("Timestamp requires a timezone offset")
    # Check both DST folds so ambiguous (fall-back) or skipped (spring-forward) local times fail loudly.
    candidates = {}
    for fold in (0, 1):
        candidate = parsed.replace(tzinfo=local_zone, fold=fold)
        instant = candidate.astimezone(timezone.utc)
        if instant.astimezone(local_zone).replace(tzinfo=None) == parsed:
            candidates[instant] = candidate
    if len(candidates) != 1:
        raise ValueError("Ambiguous or nonexistent local timestamp")
    return next(iter(candidates.values()))


@dataclass(frozen=True)
class Clock:
    """Pinned clock backed by data/meta.json so we never depend on the system clock."""

    now: datetime
    zone: ZoneInfo

    @classmethod
    def from_meta(cls, meta: dict) -> "Clock":
        zone = ZoneInfo(meta["timezone"])
        return cls(parse_timestamp(meta["now"]), zone)

    @property
    def today(self) -> date:
        return self.now.astimezone(self.zone).date()

    def stored_timestamp(self, value: str) -> datetime:
        return parse_timestamp(value, local_zone=self.zone)
