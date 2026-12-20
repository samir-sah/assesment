"""Authorised, validated tool service backed by local JSON data and state."""

from copy import deepcopy
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
from typing import Any

from .errors import ToolError
from .faq import search_faqs
from .operations import escalate, record_feedback
from .queries import (
    MAX_RESCHEDULES_PER_MONTH,
    find_roadmap,
    ordered_sessions,
    progress_in_range,
    proposed_reschedule,
    students_by_name,
)
from .state import StateStore, deduplicate_sessions
from .time_utils import Clock, parse_date, parse_timestamp
from .tool_definitions import tool_definitions


_VALID_ROLES = ("teen", "parent", "coach")
_NAIVE_TIMESTAMP = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?$"
)


class ActionLog:
    """Append-only JSONL log for successful state-changing tool calls."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.path.with_suffix(self.path.suffix + ".lock")

    @contextmanager
    def _lock(self):
        with self.lock_path.open("a", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def append(self, entry: dict) -> None:
        line = json.dumps(entry, ensure_ascii=False, allow_nan=False) + "\n"
        with self._lock():
            with self.path.open("a", encoding="utf-8") as file:
                file.write(line)
                file.flush()
                os.fsync(file.fileno())

    def clear(self) -> None:
        with self._lock():
            with self.path.open("w", encoding="utf-8") as file:
                file.flush()
                os.fsync(file.fileno())


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _public_student(student: dict) -> dict:
    # Strip stray whitespace (ST011 is stored as " aarav khanna") without altering
    # casing so mixed-case names like "Kiara D'Souza" stay intact. Also omit private
    # fields like phone, parent_ids, and joined_on.
    raw_name = student.get("name")
    name = raw_name.strip() if isinstance(raw_name, str) else raw_name
    return {
        "student_id": student["student_id"],
        "name": name,
        "grade": student["grade"],
        "coach_id": student["coach_id"],
        "status": student["status"],
    }


def _public_session(session: dict, *, include_internal: bool = False) -> dict:
    # Families only ever get the family-safe summary (empty string -> null).
    # internal_note (e.g. S012 family conflict, S010 prompt injection) is coach-only.
    summary = session.get("summary_for_family")
    result = {
        "session_id": session["session_id"],
        "student_id": session["student_id"],
        "type": session["type"],
        "mentor_name": session["mentor_name"],
        "start": session["start"],
        "duration_min": session["duration_min"],
        "status": session["status"],
        "summary": summary if isinstance(summary, str) and summary else None,
    }
    if include_internal:
        internal = session.get("internal_note")
        result["internal_note"] = internal if isinstance(internal, str) and internal else None
    return result


def _public_progress(entry: dict) -> dict:
    # Normalize lowercase student IDs (L010 has "st003") and DD/MM/YYYY dates
    # (L006, L023, L042), and omit the internal logged_by field.
    student_id = entry["student_id"].strip().upper()
    day = parse_date(entry["date"], stored=True).isoformat()
    return {
        "log_id": entry["log_id"],
        "student_id": student_id,
        "date": day,
        "text": entry["text"],
    }


class AlcoviaService:
    """Enforces identity, privacy, validation, business rules, and logging."""

    def __init__(
        self,
        data_dir: Path,
        state_dir: Path,
        actions_log_path: Path,
    ):
        self.data_dir = Path(data_dir)
        self.clock = Clock.from_meta(_load_json(self.data_dir / "meta.json"))
        students_raw = _load_json(self.data_dir / "students.json")
        self.students: dict[str, dict] = {
            row["student_id"]: row for row in students_raw
        }
        self.parents: dict[str, dict] = {
            row["parent_id"]: row for row in _load_json(self.data_dir / "parents.json")
        }
        self.coaches: dict[str, dict] = {
            row["coach_id"]: row for row in _load_json(self.data_dir / "coaches.json")
        }
        self.roadmaps: list[dict] = _load_json(self.data_dir / "roadmaps.json")
        self.progress_logs: list[dict] = _load_json(self.data_dir / "progress_logs.json")
        self.faqs: list[dict] = _load_json(self.data_dir / "faqs.json")
        self.store = StateStore(state_dir, self.data_dir / "sessions.json")
        self.action_log = ActionLog(actions_log_path)
        self._schemas = {
            item["name"]: item["parameters"] for item in tool_definitions()
        }
        self._handlers = {
            "list_students": self._list_students,
            "get_roadmap": self._get_roadmap,
            "list_sessions": self._list_sessions,
            "get_progress": self._get_progress,
            "search_faqs": self._search_faqs,
            "reschedule_session": self._reschedule_session,
            "escalate_to_coach": self._escalate_to_coach,
            "log_feedback": self._log_feedback,
        }

    def list_tools(self) -> list[dict]:
        return tool_definitions()

    def reset(self) -> dict:
        self.store.reset()
        self.action_log.clear()
        return {"ok": True, "data": {}}

    def call_tool(self, tool_name: str, payload: Any) -> dict:
        if tool_name not in self._handlers:
            raise ToolError("not_found", f"Unknown tool: {tool_name}")
        if not isinstance(payload, dict):
            raise ToolError("invalid_request", "Request body must be a JSON object.")

        caller_id = payload.get("caller_id")
        role = payload.get("role")
        args = payload.get("args", {})

        if not isinstance(caller_id, str) or not caller_id.strip():
            raise ToolError("invalid_request", "caller_id must be a nonempty string.")
        if not isinstance(role, str) or role not in _VALID_ROLES:
            raise ToolError("invalid_request", "role must be one of: teen, parent, coach.")
        if not isinstance(args, dict):
            raise ToolError("invalid_request", "args must be a JSON object.")

        # Check who is calling first so unauthorised callers fail before we even
        # validate or look up target student/session records.
        allowed_ids = self._allowed_student_ids(caller_id, role)
        self._validate_args(tool_name, args)
        data = self._handlers[tool_name](caller_id, role, allowed_ids, args)
        return {"ok": True, "data": data}

    def _allowed_student_ids(self, caller_id: str, role: str) -> set[str]:
        if role == "teen":
            if caller_id not in self.students:
                raise ToolError("forbidden", "Caller identity is not authorised.")
            return {caller_id}
        if role == "parent":
            parent = self.parents.get(caller_id)
            if parent is None:
                raise ToolError("forbidden", "Caller identity is not authorised.")
            return {
                sid for sid in parent.get("student_ids", []) if sid in self.students
            }
        coach = self.coaches.get(caller_id)
        if coach is None:
            raise ToolError("forbidden", "Caller identity is not authorised.")
        return {
            sid for sid in coach.get("student_ids", []) if sid in self.students
        }

    def _validate_args(self, tool_name: str, args: dict) -> None:
        schema = self._schemas[tool_name]
        properties = schema["properties"]
        required = schema["required"]

        unexpected = set(args) - set(properties)
        if unexpected:
            names = ", ".join(sorted(unexpected))
            raise ToolError("invalid_request", f"Unexpected argument(s): {names}.")

        missing = [key for key in required if key not in args]
        if missing:
            names = ", ".join(missing)
            raise ToolError("invalid_request", f"Missing required argument(s): {names}.")

        for key, value in args.items():
            prop = properties[key]
            if prop.get("type") == "string":
                if not isinstance(value, str):
                    raise ToolError("invalid_request", f"{key} must be a string.")
                if "minLength" in prop and len(value) < prop["minLength"]:
                    raise ToolError("invalid_request", f"{key} must be nonempty.")
                if "maxLength" in prop and len(value) > prop["maxLength"]:
                    raise ToolError(
                        "invalid_request",
                        f"{key} must be at most {prop['maxLength']} characters.",
                    )
                if "enum" in prop and value not in prop["enum"]:
                    allowed = ", ".join(prop["enum"])
                    raise ToolError("invalid_request", f"{key} must be one of: {allowed}.")
                if prop.get("pattern") == r"\S" and not value.strip():
                    raise ToolError("invalid_request", f"{key} must be nonempty.")
                if prop.get("format") == "date":
                    try:
                        parse_date(value)
                    except ValueError as exc:
                        raise ToolError(
                            "invalid_request", f"{key} must be a valid YYYY-MM-DD date."
                        ) from exc
                if tool_name == "reschedule_session" and key == "new_datetime":
                    # Ask for clarification instead of guessing IST vs UTC on a naive timestamp.
                    if _NAIVE_TIMESTAMP.fullmatch(value):
                        raise ToolError(
                            "needs_clarification",
                            "Please include an explicit timezone offset in new_datetime "
                            "(for example, 2026-12-28T17:30:00+05:30).",
                        )
                    try:
                        parse_timestamp(value)
                    except ValueError as exc:
                        raise ToolError(
                            "invalid_request",
                            "new_datetime must be a valid ISO-8601 timestamp with an explicit offset.",
                        ) from exc

    def _authorize_student(self, raw_student_id: str, allowed_ids: set[str]) -> dict:
        canonical = raw_student_id.strip().upper()
        student = self.students.get(canonical)
        if student is None:
            raise ToolError("not_found", f"Student '{raw_student_id.strip()}' was not found.")
        if canonical not in allowed_ids:
            raise ToolError(
                "forbidden", "You are not authorised to access or act for this student."
            )
        return student

    def _list_students(
        self, caller_id: str, role: str, allowed_ids: set[str], args: dict
    ) -> dict:
        del caller_id, role
        accessible = [
            self.students[sid] for sid in sorted(allowed_ids)
        ]
        try:
            matched = students_by_name(accessible, args.get("name"))
        except ValueError as exc:
            raise ToolError("invalid_request", str(exc)) from exc
        return {"students": [_public_student(row) for row in matched]}

    def _get_roadmap(
        self, caller_id: str, role: str, allowed_ids: set[str], args: dict
    ) -> dict:
        del caller_id, role
        student = self._authorize_student(args["student_id"], allowed_ids)
        try:
            roadmap = find_roadmap(self.roadmaps, student["student_id"])
        except ValueError as exc:
            raise ToolError("invalid_request", str(exc)) from exc
        if roadmap is None:
            raise ToolError(
                "not_found",
                f"No roadmap has been created yet for {student['student_id']}.",
            )
        return deepcopy(roadmap)

    def _list_sessions(
        self, caller_id: str, role: str, allowed_ids: set[str], args: dict
    ) -> dict:
        del caller_id
        student = self._authorize_student(args["student_id"], allowed_ids)
        try:
            deduped = deduplicate_sessions(self.store.read()["sessions"])
        except ValueError as exc:
            raise ToolError("invalid_request", str(exc)) from exc
        sessions = [
            row
            for row in deduped
            if row.get("student_id") == student["student_id"]
        ]
        try:
            ordered = ordered_sessions(sessions, self.clock, args.get("status"))
        except ValueError as exc:
            raise ToolError("invalid_request", str(exc)) from exc
        include_internal = role == "coach"
        return {
            "sessions": [
                _public_session(row, include_internal=include_internal) for row in ordered
            ]
        }

    def _get_progress(
        self, caller_id: str, role: str, allowed_ids: set[str], args: dict
    ) -> dict:
        del caller_id, role
        student = self._authorize_student(args["student_id"], allowed_ids)
        target_id = student["student_id"]
        entries = [
            row
            for row in self.progress_logs
            if isinstance(row.get("student_id"), str)
            and row["student_id"].strip().upper() == target_id
        ]
        try:
            filtered = progress_in_range(entries, args.get("from"), args.get("to"))
        except ValueError as exc:
            raise ToolError("invalid_request", str(exc)) from exc
        return {"entries": [_public_progress(row) for row in filtered]}

    def _search_faqs(
        self, caller_id: str, role: str, allowed_ids: set[str], args: dict
    ) -> dict:
        del caller_id, allowed_ids
        if role == "coach":
            visible = [
                row for row in self.faqs if row.get("audience") in ("all", "internal")
            ]
        else:
            visible = [row for row in self.faqs if row.get("audience") == "all"]
        try:
            results = search_faqs(visible, args["query"], as_of=self.clock.today)
        except ValueError as exc:
            raise ToolError("invalid_request", str(exc)) from exc
        return {"results": results}

    def _reschedule_session(
        self, caller_id: str, role: str, allowed_ids: set[str], args: dict
    ) -> dict:
        session_id = args["session_id"].strip()
        new_datetime = args["new_datetime"]
        month = self.clock.today.strftime("%Y-%m")
        old_start_box: dict[str, str] = {}

        def change(state: dict) -> dict:
            sessions = state["sessions"]
            matches = [
                i for i, row in enumerate(sessions) if row.get("session_id") == session_id
            ]
            if not matches:
                raise ToolError("not_found", f"Session '{session_id}' was not found.")
            if len(matches) > 1 and any(sessions[i] != sessions[matches[0]] for i in matches[1:]):
                raise ToolError("invalid_request", f"Conflicting duplicate session record: {session_id}.")
            index = matches[0]
            target = sessions[index]
            student_id = target.get("student_id")
            # Authorise inside the lock before inspecting status, time, or overlaps so
            # another family can't infer anything about a session they don't own.
            if student_id not in allowed_ids:
                raise ToolError(
                    "forbidden", "You are not authorised to reschedule this session."
                )
            reschedules = state.setdefault("reschedules", [])
            used = sum(
                1
                for entry in reschedules
                if entry.get("student_id") == student_id and entry.get("month") == month
            )
            if used >= MAX_RESCHEDULES_PER_MONTH:
                raise ToolError(
                    "invalid_request",
                    f"Monthly reschedule limit reached ({MAX_RESCHEDULES_PER_MONTH} per month).",
                )
            try:
                updated = proposed_reschedule(target, sessions, new_datetime, self.clock)
            except ValueError as exc:
                raise ToolError("invalid_request", str(exc)) from exc
            old_start_box["old_start"] = target["start"]
            for match_index in matches:
                sessions[match_index] = updated
            reschedules.append(
                {
                    "student_id": student_id,
                    "month": month,
                    "session_id": session_id,
                    "old_start": target["start"],
                    "new_start": new_datetime,
                    "recorded_at": self.clock.now.isoformat(),
                }
            )
            return updated

        # Append to actions_log.jsonl only after state.json has been committed safely.
        updated = self.store.update(change)
        self.action_log.append(
            {
                "timestamp": self.clock.now.isoformat(),
                "tool": "reschedule_session",
                "caller_id": caller_id,
                "role": role,
                "student_id": updated["student_id"],
                "args": {"session_id": session_id, "new_datetime": new_datetime},
                "result": {
                    "session_id": updated["session_id"],
                    "old_start": old_start_box["old_start"],
                    "new_start": updated["start"],
                },
            }
        )
        return {"session": _public_session(updated, include_internal=False)}

    def _escalate_to_coach(
        self, caller_id: str, role: str, allowed_ids: set[str], args: dict
    ) -> dict:
        student = self._authorize_student(args["student_id"], allowed_ids)
        try:
            task = escalate(self.store, student, args["reason"], args["summary"])
        except ValueError as exc:
            raise ToolError("invalid_request", str(exc)) from exc
        self.action_log.append(
            {
                "timestamp": self.clock.now.isoformat(),
                "tool": "escalate_to_coach",
                "caller_id": caller_id,
                "role": role,
                "student_id": task["student_id"],
                "args": {
                    "student_id": task["student_id"],
                    "reason": task["reason"],
                    "summary": task["summary"],
                },
                "result": {
                    "task_id": task["task_id"],
                    "student_id": task["student_id"],
                    "coach_id": task["coach_id"],
                    "reason": task["reason"],
                },
            }
        )
        return {
            "task": {
                "task_id": task["task_id"],
                "student_id": task["student_id"],
                "coach_id": task["coach_id"],
                "reason": task["reason"],
            }
        }

    def _log_feedback(
        self, caller_id: str, role: str, allowed_ids: set[str], args: dict
    ) -> dict:
        student = self._authorize_student(args["student_id"], allowed_ids)
        try:
            feedback = record_feedback(self.store, student["student_id"], args["text"])
        except ValueError as exc:
            raise ToolError("invalid_request", str(exc)) from exc
        self.action_log.append(
            {
                "timestamp": self.clock.now.isoformat(),
                "tool": "log_feedback",
                "caller_id": caller_id,
                "role": role,
                "student_id": feedback["student_id"],
                "args": {
                    "student_id": feedback["student_id"],
                    "text": feedback["text"],
                },
                "result": {
                    "feedback_id": feedback["feedback_id"],
                    "student_id": feedback["student_id"],
                },
            }
        )
        return {
            "feedback": {
                "feedback_id": feedback["feedback_id"],
                "student_id": feedback["student_id"],
            }
        }
