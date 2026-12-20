"""Persist business operations using a local state store."""

from .actions import prepare_escalation, prepare_feedback
from .queries import MAX_RESCHEDULES_PER_MONTH, proposed_reschedule
from .state import StateStore
from .time_utils import Clock


def reschedule(store: StateStore, session_id: str, new_datetime: str, clock: Clock) -> dict:
    """Move a session and record the move against the student's monthly cap (FAQ F017)."""
    month = clock.today.strftime("%Y-%m")

    def change(state: dict) -> dict:
        sessions = state["sessions"]
        matches = [i for i, row in enumerate(sessions) if row.get("session_id") == session_id]
        if len(matches) != 1:
            raise ValueError("Session not found or duplicated")
        index = matches[0]
        target = sessions[index]
        student_id = target.get("student_id")
        reschedules = state.setdefault("reschedules", [])
        # Count moves made in the current dataset month before touching the session.
        used = sum(
            1
            for entry in reschedules
            if entry.get("student_id") == student_id and entry.get("month") == month
        )
        if used >= MAX_RESCHEDULES_PER_MONTH:
            raise ValueError(
                f"Monthly reschedule limit reached ({MAX_RESCHEDULES_PER_MONTH} per month)"
            )
        updated = proposed_reschedule(target, sessions, new_datetime, clock)
        sessions[index] = updated
        reschedules.append(
            {
                "student_id": student_id,
                "month": month,
                "session_id": session_id,
                "old_start": target.get("start"),
                "new_start": new_datetime,
                "recorded_at": clock.now.isoformat(),
            }
        )
        return updated

    return store.update(change)


def escalate(store: StateStore, student: dict, reason: str, summary: str) -> dict:
    task = prepare_escalation(student, reason, summary)

    def change(state: dict) -> dict:
        state["tasks"].append(task)
        return task

    return store.update(change)


def record_feedback(store: StateStore, student_id: str, text: str) -> dict:
    feedback = prepare_feedback(student_id, text)

    def change(state: dict) -> dict:
        state["feedback"].append(feedback)
        return feedback

    return store.update(change)
