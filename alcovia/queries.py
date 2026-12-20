"""Pure operations on records supplied by the caller."""

from datetime import date, timedelta, timezone

from .time_utils import Clock, parse_date, parse_timestamp


# Rules taken directly from the latest programme FAQs (F016 and F017).
MIN_RESCHEDULE_NOTICE = timedelta(hours=12)
MAX_RESCHEDULES_PER_MONTH = 3


def _is_winter_break(day: date) -> bool:
    """Programme winter break runs from 30 December through 3 January (FAQ F016)."""
    return (day.month == 12 and day.day >= 30) or (day.month == 1 and day.day <= 3)


def students_by_name(students: list[dict], name: str | None = None) -> list[dict]:
    if name is None:
        return list(students)
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Name must be a nonempty string")
    # Strip and casefold so queries match messy names like " aarav khanna" (ST011).
    needle = name.strip().casefold()
    return [
        student for student in students
        if isinstance(student.get("name"), str) and needle in student["name"].casefold()
    ]


def find_roadmap(roadmaps: list[dict], student_id: str) -> dict | None:
    matches = [row for row in roadmaps if row.get("student_id") == student_id]
    if len(matches) > 1:
        raise ValueError("Multiple roadmaps for student")
    return matches[0] if matches else None


def ordered_sessions(sessions: list[dict], clock: Clock, status: str | None = None) -> list[dict]:
    """Return non-cancelled sessions sorted earliest-first using the dataset clock."""
    if status not in (None, "upcoming", "past"):
        raise ValueError("Invalid session status filter")
    now = clock.now.astimezone(timezone.utc)
    rows = []
    for session in sessions:
        # Cancelled sessions (like S009) are excluded from every listing view.
        if session.get("status") not in ("scheduled", "completed"):
            continue
        try:
            start = clock.stored_timestamp(session.get("start")).astimezone(timezone.utc)
        except ValueError:
            continue
        # Compare against the real start instant, not the status label—so a past
        # session still marked "scheduled" (like S006) shows up under "past".
        if status == "upcoming" and start < now or status == "past" and start >= now:
            continue
        rows.append((start, str(session.get("session_id", "")), session))
    return [row for _, _, row in sorted(rows, key=lambda item: item[:2])]


def progress_in_range(
    entries: list[dict], start: str | None = None, end: str | None = None
) -> list[dict]:
    """Filter progress logs inclusively by date and return them earliest-first."""
    lower = parse_date(start) if start is not None else None
    upper = parse_date(end) if end is not None else None
    if lower and upper and lower > upper:
        raise ValueError("Start date is after end date")
    rows = []
    for entry in entries:
        try:
            day = parse_date(entry.get("date"), stored=True)
        except ValueError:
            continue
        if (lower is None or day >= lower) and (upper is None or day <= upper):
            rows.append((day, str(entry.get("log_id", "")), entry))
    return [row for _, _, row in sorted(rows, key=lambda item: item[:2])]


def proposed_reschedule(session: dict, sessions: list[dict], new_datetime: str, clock: Clock) -> dict:
    """Validate a move against all scheduling rules and return a copy without mutating inputs."""
    if not session.get("session_id") or not session.get("student_id"):
        raise ValueError("Incomplete session")
    if session.get("status") != "scheduled":
        raise ValueError("Session is not scheduled")
    old = clock.stored_timestamp(session.get("start")).astimezone(timezone.utc)
    now = clock.now.astimezone(timezone.utc)
    if old < now:
        raise ValueError("Session is in the past")
    # Enforces FAQ F017 (catches sessions starting soon like S007 at 1.5h from now).
    if old - now < MIN_RESCHEDULE_NOTICE:
        raise ValueError("Sessions require at least 12 hours' notice to reschedule")
    new = parse_timestamp(new_datetime).astimezone(timezone.utc)
    if new < now:
        raise ValueError("Requested time is in the past")
    if new == old:
        raise ValueError("Session already has that time")

    duration = session.get("duration_min")
    if type(duration) is not int or duration <= 0:
        raise ValueError("Invalid session duration")
    end = new + timedelta(minutes=duration)
    # Check winter break in the programme timezone (IST); subtract 1µs so a session
    # ending right at 00:00 on Dec 30 still counts as Dec 29.
    new_local_start = new.astimezone(clock.zone).date()
    new_local_end = (end - timedelta(microseconds=1)).astimezone(clock.zone).date()
    if _is_winter_break(new_local_start) or _is_winter_break(new_local_end):
        raise ValueError("Requested time falls during winter break (30 December to 3 January)")
    # Check half-open interval overlap [start, end) against the same student's other
    # scheduled sessions, so back-to-back sessions are allowed.
    for other in sessions:
        if (
            other.get("session_id") == session["session_id"]
            or other.get("student_id") != session["student_id"]
            or other.get("status") != "scheduled"
        ):
            continue
        other_start = clock.stored_timestamp(other.get("start")).astimezone(timezone.utc)
        other_duration = other.get("duration_min")
        if type(other_duration) is not int or other_duration <= 0:
            raise ValueError("Invalid session duration")
        other_end = other_start + timedelta(minutes=other_duration)
        if new < other_end and other_start < end:
            raise ValueError("Requested time overlaps another session")
    return {**session, "start": new_datetime}
