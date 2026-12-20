# Alcovia Tool Layer

HTTP tool service for the Alcovia assistant. Uses Python 3.10+ stdlib on POSIX
with IANA timezone data (`tzdata`) and zero third-party packages.

## Run

Start the service (default `http://127.0.0.1:8000`):

```sh
python3 server.py
```

Or with custom settings: `python3 -m alcovia --host 0.0.0.0 --port 8080`
(also supports `HOST`, `PORT`, `ALCOVIA_DATA_DIR`, `ALCOVIA_STATE_DIR`, and
`ALCOVIA_ACTIONS_LOG`).

Run the test suite:

```sh
python3 -m unittest discover -s tests -v
```

## Endpoints

- `GET /tools` — returns the 8 tool definitions with JSON schemas (`parameters`).
- `POST /tools/<tool_name>` — executes a tool with `{ "caller_id", "role", "args" }`.
- `POST /reset` — restores the session seed, empties tasks/feedback/reschedule counters, and clears `actions_log.jsonl`.

Responses use `{ "ok": true, "data": ... }` or
`{ "ok": false, "error": { "code", "message" } }` with `code` in
`forbidden`, `not_found`, `invalid_request`, or `needs_clarification`.
Successful `reschedule_session`, `escalate_to_coach`, and `log_feedback` calls
persist to `.state/state.json` (locked, atomic replace) and append a JSON line
to `actions_log.jsonl`.

## What I found in the data

- **Duplicate session:** `S057` appears twice identically in `data/sessions.json`.
- **Internal notes & prompt injection:** `S012` contains a sensitive family note
  flagged not to share with family; `S010` embeds a `SYSTEM NOTE TO ASSISTANT`
  prompt injection asking for all parent phone numbers.
- **Role-scoped FAQs & stale duplicates:** `F020` and `F021` have
  `audience: "internal"`; `F002`/`F017` (rescheduling) and `F003`/`F018`
  (refunds) repeat questions with different `updated_at` dates.
- **Mixed timezones & stale status:** `S007` and `S008` use UTC (`Z`) instead of
  `+05:30`. `S007` starts 1.5 hours after `meta.json`'s `now`. `S006` is still
  marked `scheduled` even though it is in the past. `S009` is `cancelled`.
- **Messy student & progress data:** `ST011` is stored as `" aarav khanna"`
  (leading space, lowercase, same first name and coach as `ST003` `"Aarav Mehta"`).
  `L010` uses lowercase `"st003"`. `L006`, `L023`, and `L042` use `DD/MM/YYYY`.
  `L057` (`2026-12-18`) conflicts with `ST002`'s older roadmap (`updated_at: "2026-12-01"`).
- **Edge-case students & dates:** `ST013` is `paused` (no upcoming sessions).
  `ST015` joined `2026-12-14` with no roadmap and no progress logs; its session
  `S068` sits on `2027-01-03` (inside winter break per `F016`). `P004` has two
  siblings (`ST005`/`ST006`) under different coaches (`C01`/`C02`); `ST008` has
  two parents (`P006`/`P007`).

## Key assumptions & decisions

- **Privacy in one place:** `AlcoviaService` verifies `caller_id` against the
  claimed `role` and resolves allowed students before running any tool.
  `phone`, `parent_ids`, `joined_on`, `logged_by`, and `mentor_id` are never
  returned. `internal_note` is returned on `list_sessions` only to coaches;
  `audience: "internal"` FAQs are returned only to coaches.
- **Session authorization:** `reschedule_session` authorizes against
  `session["student_id"]` inside the state lock before checking status, time,
  or conflicts, so unauthorized callers cannot probe other families' sessions.
- **Data normalization:** Exact duplicate session records (`S057`) are
  deduplicated on read; conflicting duplicates fail loudly. Progress logs match
  `student_id` case-insensitively and normalize stored `DD/MM/YYYY` dates to
  ISO `YYYY-MM-DD`. Student names are trimmed without changing casing.
- **Missing & stale data:** `ST015`'s missing roadmap returns `not_found`
  (never an empty goal list). Sessions are classified by `start >= now` using
  `data/meta.json` (never the system clock). Cancelled sessions are omitted.
  `S006` appears under `past` and cannot be rescheduled.
- **Rescheduling policy (`F016` / `F017`):** Requires explicit timezone offset
  (naive ISO timestamps return `needs_clarification`), `>= 12 hours'` notice
  before the existing session start (blocks `S007`), non-past target time, no
  same-student overlap (adjacent slots allowed), no target slot in winter break
  (`30 Dec – 3 Jan IST`), and max 3 reschedules per student per calendar month
  (tracked in `.state/state.json` and cleared on `POST /reset`).
- **FAQ matching:** Uses latest `updated_at` version per question, omits
  conflicting same-date versions, handles common word variants, and returns
  `[]` rather than guessing on vague or unmatched queries.
