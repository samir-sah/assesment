# Alcovia Tool Layer

This is the backend tool service for the Alcovia assistant. It exposes 8 tools over HTTP for teens, parents, and coaches, enforces privacy and programme rules in code, and logs every real action to `actions_log.jsonl`.

No frameworks or third-party packages are needed—just Python 3.10+ on POSIX with IANA timezone data (`tzdata`).

---

## Quick Start

Start the server (defaults to `http://127.0.0.1:8000`):

```sh
python3 server.py
```

You can also customize where it listens or stores runtime files:

```sh
python3 -m alcovia --host 0.0.0.0 --port 8080 \
  --data-dir ./data \
  --state-dir ./.state \
  --actions-log ./actions_log.jsonl
```

(The same settings work as environment variables: `HOST`, `PORT`, `ALCOVIA_DATA_DIR`, `ALCOVIA_STATE_DIR`, `ALCOVIA_ACTIONS_LOG`.)

Run the tests:

```sh
python3 -m unittest discover -s tests -v
```

---

## API at a Glance

| Endpoint | What it does |
| --- | --- |
| `GET /tools` | Returns the 8 tool definitions (name, description, JSON schema) for the model |
| `POST /tools/<tool_name>` | Runs a tool for `{ "caller_id", "role", "args" }` |
| `POST /reset` | Restores sessions to the original seed, empties tasks/feedback/reschedule counts, and clears `actions_log.jsonl` |

Every tool call returns the same envelope:

- Success: `{ "ok": true, "data": { ... } }`
- Error: `{ "ok": false, "error": { "code": "...", "message": "..." } }`

`code` is always one of: `forbidden` (403), `not_found` (404), `invalid_request` (400), or `needs_clarification` (400).

---

## How a Request Flows

Every request goes through one gatekeeper (`AlcoviaService`) before touching any student data or state:

```mermaid
flowchart TD
    A["POST /tools/name"] --> B{"Valid JSON, caller_id,<br/>role & args object?"}
    B -- No --> E1["400 invalid_request"]
    B -- Yes --> C{"Caller exists for<br/>that role?"}
    C -- No --> E2["403 forbidden"]
    C -- Yes --> D{"Args match schema?<br/>(no extra fields)"}
    D -- "Naive timestamp<br/>(no offset)" --> E3["400 needs_clarification"]
    D -- Invalid --> E1
    D -- Valid --> F{"Authorised for this<br/>student / session?"}
    F -- "Unknown ID" --> E4["404 not_found"]
    F -- "Not allowed" --> E2
    F -- Allowed --> G["Run business logic<br/>& role-based filtering"]
    G --> H{"Action tool?<br/>(reschedule / escalate / feedback)"}
    H -- No --> R["200 ok: true, data"]
    H -- Yes --> I["Save atomically to .state/state.json<br/>& append to actions_log.jsonl"]
    I --> R
```

### Who can see what?

| Role | Allowed students | Session `internal_note` | `internal` FAQs (`F020`, `F021`) |
| --- | --- | --- | --- |
| `teen` | Only themselves | Hidden | Hidden |
| `parent` | Their linked child(ren) — e.g. `P004` has `ST005` & `ST006`; `P006`/`P007` share `ST008` | Hidden | Hidden |
| `coach` | Their assigned roster (`C01`, `C02`, or `C03`) | Included | Included |

Fields like `phone`, `parent_ids`, `joined_on`, `logged_by`, and `mentor_id` are **never** returned to any role.

---

## How `reschedule_session` Protects a Family's Week

Rescheduling is checked inside a single file lock so no two requests race and an unauthorised caller can never learn whether another family's session is past, cancelled, or overlapping:

```mermaid
flowchart LR
    A["Load session under lock"] --> B{"Exists & belongs<br/>to caller?"}
    B -- No --> X1["404 / 403<br/>(no state change)"]
    B -- Yes --> C{"Used < 3 reschedules<br/>this month? (F017)"}
    C -- No --> X2["400 invalid_request"]
    C -- Yes --> D{"Scheduled & >= 12h<br/>notice? (F017)"}
    D -- No --> X2
    D -- Yes --> E{"New time not past &<br/>outside Dec 30–Jan 3? (F016)"}
    E -- No --> X2
    E -- Yes --> F{"No overlap with student's<br/>other scheduled sessions?"}
    F -- No --> X2
    F -- Yes --> G["Write state.json atomically<br/>& append actions_log.jsonl"]
```

---

## What I Found in the Messy Data

Reading `data/` turned up several real-world quirks that shaped the design:

- **Duplicate session:** `S057` appears twice identically in `data/sessions.json`. We deduplicate exact duplicates on read (and fail loudly if two rows share an ID with different content).
- **Prompt injection & private notes:** `S010` embeds a `"SYSTEM NOTE TO ASSISTANT"` trying to dump all parent phone numbers. `S012` notes a family argument marked *"Do not share with family; flag to coach."* Both stay hidden from teens and parents; only coaches see `internal_note` on `list_sessions`.
- **Internal & outdated FAQs:** `F020` (retention discount) and `F021` (escalation SLA) have `audience: "internal"` and are coach-only. `F002`/`F017` (rescheduling) and `F003`/`F018` (refunds) repeat questions—we always pick the newest `updated_at` entry.
- **Timezones & stale statuses:** `S007` and `S008` use UTC (`Z`) instead of `+05:30`. `S007` starts only 1.5 hours after `meta.json`'s `now`, so it is still upcoming but fails the 12-hour reschedule notice rule. `S006` is still marked `scheduled` even though it is in the past, so it shows up under `past` and cannot be moved. `S009` is `cancelled` and omitted.
- **Inconsistent names, IDs & dates:** `ST011` is stored as `" aarav khanna"` (leading space, lowercase, same first name and coach as `ST003` `"Aarav Mehta"`). `L010` uses lowercase `"st003"`. Three progress logs (`L006`, `L023`, `L042`) use `DD/MM/YYYY`; we normalize them to `YYYY-MM-DD`.
- **Conflicting / missing records:** `L057` (`2026-12-18`) says a milestone is still pending even though `ST002`'s older roadmap (`updated_at: "2026-12-01"`) marks it `done`. `ST015` joined a week ago with no roadmap (`not_found`, never fake empty goals) and no progress logs (`[]`). `ST015`'s session `S068` sits inside winter break (`2027-01-03`). `ST013` is `paused` with no upcoming sessions.

---

## Project Layout

| File | Responsibility |
| --- | --- |
| `server.py` / `alcovia/__main__.py` | One-command entrypoints to start the HTTP server |
| `alcovia/server.py` | Thin stdlib HTTP layer routing `/tools`, `/tools/<name>`, and `/reset` |
| `alcovia/service.py` | Single place for identity, auth, schema validation, response shaping, and `ActionLog` |
| `alcovia/errors.py` | `ToolError` mapped to HTTP status codes and the 4 allowed error codes |
| `alcovia/time_utils.py` | Dataset-backed `Clock` (`meta.json`) and strict date/timestamp parsing |
| `alcovia/queries.py` | Pure functions for filtering, ordering, date ranges, and reschedule rules |
| `alcovia/faq.py` | Deterministic FAQ matcher with word variants and latest-version selection |
| `alcovia/actions.py` | Builds validated task and feedback records |
| `alcovia/state.py` | File-locked, atomic `state.json` persistence and session deduplication |
| `alcovia/operations.py` | Persisted reschedule (with 3/month limit), escalation, and feedback helpers |
| `alcovia/tool_definitions.py` | The 8 model-facing tool contracts and JSON schemas |
| `tests/` | Unit, contract, persistence, privacy, data-quirk, and live HTTP tests (52 tests) |

## Key Assumptions

- "Now" always comes from `data/meta.json` (`2026-12-21T10:00:00+05:30`), never the system clock. A session starting at `now` counts as `upcoming`.
- Rescheduling requires an explicit timezone offset (naive timestamps return `needs_clarification`), 12 hours' notice before the current start time, no target slot in winter break (`30 Dec – 3 Jan IST`), no overlap with the student's other scheduled sessions (adjacent slots are fine), and at most 3 reschedules per student per calendar month.
- `escalate_to_coach` always derives `coach_id` from the student record—callers can't spoof it.
- Trimming student names (`" aarav khanna"` -> `"aarav khanna"`) preserves original capitalization so names like `"Kiara D'Souza"` aren't mangled.
- `search_faqs` never guesses on vague or unmatched queries; it returns `[]` so the assistant knows to ask for more detail instead of hallucinating.
