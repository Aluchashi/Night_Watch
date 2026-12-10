# Night Watch API

Python/FastAPI implementation scaffold for the Byte City Mission 01 API.

## Run locally

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8000
```

The service exposes `GET /health` and `POST /decide`. Per-session balances, rule state, event history, duplicate responses and holds are kept in process memory. Keep a single service process for a night; state is lost if the process restarts.

## Code layout

- `main.py`: Uvicorn entry point (`main:app`).
- `nightwatch/api.py`: FastAPI endpoints and session registry.
- `nightwatch/ordering.py`: per-session ordering, duplicate and stale handling.
- `nightwatch/validation.py`: event constants and request validation.
- `nightwatch/schemas.py`: compatibility shim re-exporting `nightwatch.validation`.
- `nightwatch/features.py`: history-based feature calculations.
- `nightwatch/rules.py`: English rule translation and evaluation.
- `nightwatch/engine.py`: per-night ordering, ledger, holds and account state.
- `check_night0.py`: replays the supplied sample against the running API.
- `tests/replay_night0.py`: replays Night 0 and diffs every response field.
- `tests/test_night_scenarios.py`: own night covering duplicate, lost event,
  double spend, freeze-then-transfer and the validation contract.
- `tests/run_all.py`: runs every check.

## Ordering

Each session keeps one ordered stream of deliveries.

- `next_seq` is the sequence number the session waits for.
- Every accepted `seq` maps to a `Future` that carries its response, so a
  caller awaits its own event.
- A missing sequence number is a *gap*. The session waits `gap_timeout_ms`
  (1500 ms in Night 0) and then skips ahead to the lowest buffered sequence
  number. The window is measured from the moment the gap is observed;
  arrivals for other sequence numbers never extend it.
- A skipped sequence number that arrives later is answered `409 STALE_SEQ`.
- A repeated delivery replays the stored response byte for byte. The same
  sequence number with a different payload is `409 PAYLOAD_MISMATCH`.

Night 0 exercises the gap path with its `[4, 3]` out-of-order wave: `seq 4`
 arrives first and waits, `seq 3` fills the gap and both are processed in
order.

## Validation

Every rejected delivery answers with one error code and HTTP 400:

| Code | Meaning |
| --- | --- |
| `MALFORMED_JSON` | The body is not a JSON object. |
| `MISSING_FIELD` | A required field is absent or `null`. |
| `INVALID_FIELD` | A field has the wrong type, range or shape. |
| `UNKNOWN_TYPE` | `type` is not a documented event type. |
| `UNKNOWN_SESSION` | `session_id` names no started session. |
| `UNKNOWN_ACCOUNT` | `account_id` is not in the session's account list. |

A 400 never changes session state and never consumes a sequence number. A
rule set that cannot be compiled answers `422 COMPILATION_FAILED`; the
sequence number *is* consumed there, because the delivery itself was well
formed and the session has to keep moving.

## Replay the supplied Night 0 JSON

With the API running on `http://127.0.0.1:8000`, run:

```powershell
python tests/replay_night0.py --url http://127.0.0.1:8000
```

The checker replays the seven deliveries, sends the Night 0 `[4, 3]` out-of-order wave concurrently, and diffs HTTP status and response JSON with the fixture's expected values.

Run it without a server by driving the ASGI app in process:

```powershell
python tests/replay_night0.py --in-process
```

## Ordering regression check

```powershell
python tests/test_night_scenarios.py
```

This small in-process night covers exact duplicate replay, changed-payload
conflicts (preventing a double-spend), a lost sequence and its later
`STALE_SEQ` response, and a transfer after a freeze.

## Run every check

```powershell
python tests/run_all.py
```

## Current implementation notes

- `nightwatch/validation.py` owns input validation. A `400` changes neither state nor sequence position; well-formed rule compilation failures return `422` and consume their sequence position.
- `nightwatch/ordering.py` owns per-session sequencing: `seq -> Future`, a gap timer (1500 ms in Night 0), idempotent duplicate replay, payload-mismatch conflicts, and stale skipped sequences.
- The ledger handles incoming and outgoing money, internal transfers, analyst verdicts, hold capacity and account freezes.
- A deterministic English rule-text translator, rule evaluator and feature calculator are included. Rule text follows the published conventions; inspect and extend `ALIASES` when adding supported natural phrases. The official rule language allows varied wording, so the translator should be checked against the supplied Night 0 rule texts and expanded before relying on it for hidden wording.
- No AI service/API is required by this implementation.

## Before deployment

Create a new GitHub repository after the problem release, commit the work during the contest, deploy this service to a public HTTPS host, and keep it available throughout evaluation. Add the deployed URL and commit hash to the submission. Include all AI tools used in the README if any are added later.
