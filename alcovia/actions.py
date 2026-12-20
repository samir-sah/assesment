"""Prepare business records without writing or sending them."""

from uuid import uuid4


def _text(value: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"Expected nonempty text of at most {limit} characters")
    return value


def prepare_escalation(student: dict, reason: str, summary: str) -> dict:
    """Build a coach task using the student's real coach assignment (never caller input)."""
    student_id = _text(student.get("student_id"), 64)
    coach_id = _text(student.get("coach_id"), 64)
    reason = _text(reason, 120).strip()
    summary = _text(summary, 2000)
    return {
        "task_id": f"T-{uuid4().hex}",
        "student_id": student_id,
        "coach_id": coach_id,
        "reason": reason,
        "summary": summary,
    }


def prepare_feedback(student_id: str, text: str) -> dict:
    """Build a feedback record while keeping the user's original wording intact."""
    student_id = _text(student_id, 64)
    text = _text(text, 4000)
    return {"feedback_id": f"FB-{uuid4().hex}", "student_id": student_id, "text": text}
