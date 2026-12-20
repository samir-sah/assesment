"""Model-facing contracts for the assignment's eight tools."""

from copy import deepcopy


def _text(description: str, limit: int) -> dict:
    return {
        "type": "string",
        "minLength": 1,
        "maxLength": limit,
        "pattern": r"\S",
        "description": description,
    }


def _tool(name: str, description: str, properties: dict, required: tuple = ()) -> dict:
    return {
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        },
    }


_STUDENT = _text("Student ID from the conversation or student list.", 64)
_DATE = {"type": "string", "format": "date", "description": "Inclusive date in YYYY-MM-DD format."}
_DEFINITIONS = [
    _tool(
        "list_students",
        "List the students this caller is authorised to view or act for, optionally filtered by "
        "full or partial name (case-insensitive). Use this first when the intended student ID is "
        "unclear. If multiple students match a name, ask the caller which one they mean before "
        "reading details or taking actions. Returns an empty list if no accessible student matches.",
        {"name": _text("Optional full or partial student name to filter by.", 100)},
    ),
    _tool(
        "get_roadmap",
        "Retrieve a student's goals and milestones with statuses and due dates. Call with the "
        "student_id from list_students or the conversation. If the student has no roadmap yet, "
        "the tool returns not_found—do not treat that as completed work. Compare updated_at "
        "against get_progress if checking whether milestones are current. Returns forbidden for "
        "students the caller cannot access.",
        {"student_id": _STUDENT},
        ("student_id",),
    ),
    _tool(
        "list_sessions",
        "List a student's non-cancelled sessions sorted by start time (earliest first). "
        "Optionally set status to 'upcoming' or 'past'; omit status to see both. Classification "
        "uses the start timestamp against the current clock, so a past session still marked "
        "scheduled appears under 'past'. Coaches also receive internal_note on each session; "
        "teens and parents only receive the family-safe summary. Returns forbidden for "
        "inaccessible students.",
        {
            "student_id": _STUDENT,
            "status": {
                "type": "string",
                "enum": ["upcoming", "past"],
                "description": "Optional time filter: upcoming (start >= now) or past (start < now).",
            },
        },
        ("student_id",),
    ),
    _tool(
        "get_progress",
        "Retrieve a student's progress log entries sorted by date (earliest first). Optional "
        "from and to dates are inclusive YYYY-MM-DD bounds. Returns an empty list when no entries "
        "fall in range (or the student has none yet). Returns invalid_request if from is after to, "
        "or forbidden for inaccessible students.",
        {"student_id": _STUDENT, "from": _DATE, "to": _DATE},
        ("student_id",),
    ),
    _tool(
        "search_faqs",
        "Search the Alcovia programme FAQ for answers visible to the caller's role. Internal "
        "staff FAQs are returned only to coaches, never to teens or parents. Duplicate questions "
        "resolve to the latest updated_at version. Provide a specific question or topic; an empty "
        "results list means no reliable answer was found—do not guess. Ask for clarification if "
        "the question is too vague.",
        {"query": _text("Specific question or topic to search for.", 500)},
        ("query",),
    ),
    _tool(
        "reschedule_session",
        "Move an upcoming scheduled session to a new date and time. Requires session_id and "
        "new_datetime as an ISO-8601 timestamp with an explicit timezone offset (e.g. "
        "2026-12-28T17:30:00+05:30). If the user omitted the date, time or timezone, do not call "
        "this tool—ask them first (or surface needs_clarification). Enforces programme rules: "
        "cannot move cancelled, completed or past sessions; requires at least 12 hours' notice "
        "before the current start time; blocks winter break (30 Dec to 3 Jan IST); blocks "
        "overlaps with the student's other scheduled sessions; max 3 reschedules per student per "
        "month. Returns forbidden for sessions belonging to another family or coach roster. "
        "Only report success when ok is true. Does not send notifications.",
        {
            "session_id": _text("ID of the scheduled session to move.", 64),
            "new_datetime": {
                "type": "string",
                "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?(Z|[+-][0-9]{2}:[0-9]{2})$",
                "description": "New ISO-8601 start timestamp with explicit timezone offset, such as 2026-12-28T17:30:00+05:30.",
            },
        },
        ("session_id", "new_datetime"),
    ),
    _tool(
        "escalate_to_coach",
        "Create a follow-up task assigned to the student's coach (derived automatically from the "
        "student record). Provide student_id, a concise reason, and a summary containing the "
        "context the coach needs. Ask the caller for missing details before calling if the "
        "request is unclear. Returns forbidden for inaccessible students. Only logs the task; "
        "does not send a message or email.",
        {
            "student_id": _STUDENT,
            "reason": _text("Short reason or category for the escalation (e.g. mentor_change).", 120),
            "summary": _text("Context the coach needs to understand and act on the task.", 2000),
        },
        ("student_id", "reason", "summary"),
    ),
    _tool(
        "log_feedback",
        "Record feedback or a complaint about the programme for an authorised student. Provide "
        "student_id and the caller's feedback text verbatim. Ask which student is intended if "
        "unclear. Returns forbidden for inaccessible students. Only stores the record; does not "
        "send a message.",
        {"student_id": _STUDENT, "text": _text("Feedback or complaint text to record.", 4000)},
        ("student_id", "text"),
    ),
]


def tool_definitions() -> list[dict]:
    """Return independent copies of the tool contracts."""
    return deepcopy(_DEFINITIONS)
