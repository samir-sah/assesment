"""Local persistence for business records. No HTTP or action logging."""

from collections.abc import Callable
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import tempfile
from typing import TypeVar


T = TypeVar("T")


def deduplicate_sessions(sessions: list[dict]) -> list[dict]:
    """Collapse exact duplicate rows (like S057 in the seed) and reject conflicting IDs."""
    seen: dict[str, dict] = {}
    unique: list[dict] = []
    for session in sessions:
        session_id = session.get("session_id")
        if session_id is None:
            unique.append(session)
            continue
        if session_id in seen:
            if seen[session_id] != session:
                raise ValueError(f"Conflicting duplicate session record: {session_id}")
            continue
        seen[session_id] = session
        unique.append(session)
    return unique


class StateStore:
    """Keep mutable records separate from the original session seed."""

    def __init__(self, directory: Path, session_seed: Path):
        self.directory = Path(directory)
        self.session_seed = Path(session_seed)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "state.json"

    @contextmanager
    def _lock(self):
        # POSIX advisory lock so concurrent requests/threads never clobber each other's writes.
        with (self.directory / "state.lock").open("a") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _original(self) -> dict:
        # Leave the seed rows untouched here so reset matches data/sessions.json verbatim;
        # the service layer handles collapsing exact duplicates like S057 on read.
        sessions = json.loads(self.session_seed.read_text(encoding="utf-8"))
        return {"sessions": sessions, "tasks": [], "feedback": [], "reschedules": []}

    def _read(self) -> dict:
        if not self.path.exists():
            return self._original()
        state = json.loads(self.path.read_text(encoding="utf-8"))
        # Backfill newer keys if loading an older state.json file.
        state.setdefault("tasks", [])
        state.setdefault("feedback", [])
        state.setdefault("reschedules", [])
        return state

    def _write(self, state: dict) -> None:
        # Write to a temp file in the same directory, fsync, then atomically replace state.json.
        # If JSON serialization or writing fails, the previous state.json stays untouched.
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.directory, delete=False
            ) as file:
                temporary = Path(file.name)
                json.dump(state, file, ensure_ascii=False, allow_nan=False)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def read(self) -> dict:
        with self._lock():
            return self._read()

    def update(self, change: Callable[[dict], T]) -> T:
        """Persist a change only if the callback and serialization succeed."""
        with self._lock():
            state = self._read()
            result = change(state)
            self._write(state)
            return result

    def reset(self) -> None:
        with self._lock():
            self._write(self._original())
