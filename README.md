# Night Watch API

Python/FastAPI implementation scaffold for the Byte City Mission 01 API.

## Run locally

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8000
```

The service exposes `GET /health` and `POST /decide`. Per-session balances, rule state, event history, duplicate responses and holds are kept in process memory. Run exactly one worker process (no `--workers N`): state is lost if the process restarts, and a second worker would not see the first one's nights. A finished night is dropped from memory 30 minutes after its `SESSION_END`.

## Code layout

- `main.py`: Uvicorn entry point (`main:app`).
- `nightwatch/api.py`: FastAPI endpoints and session registry.
- `nightwatch/ordering.py`: per-session ordering, duplicate and stale handling.
- `nightwatch/validation.py`: event constants and request validation.
- `nightwatch/schemas.py`: compatibility shim re-exporting `nightwatch.validation`.
- `nightwatch/features.py`: history-based feature calculations.
- `nightwatch/parser.py`: translates the desk's English rule texts into compiled rules (outcome, all/any/not tree, fact/op/value leaves).
- `nightwatch/rules.py`: built-in facts, rule evaluation and the `facts` block of responses.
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
- A missing sequence number is a *gap*. The session waits two gap windows
  (`2 x gap_timeout_ms`, 3 s with the 1500 ms of Night 0) and then skips ahead
  to the lowest buffered sequence number. The window is measured from when the
  earliest still-buffered later event arrived (that is when the gap became
  known); arrivals for other sequence numbers never extend it, and several
  gaps in a row share one window. The extra window absorbs internet delay
  between requests of one out-of-order wave (to Render: p95 2.6 s); a lost
  event's late copy comes at least 5.5 s after the wave, so it is still stale.
- A skipped sequence number that arrives later is answered `409 STALE_SEQ`.
- An event still buffered when its request reaches the 7.5 s budget is
  withdrawn and answered `503`, so it never moves money afterwards (the grader
  counts a timed-out event as having no effect).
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
- A deterministic English rule-text translator (`nightwatch/parser.py`), rule evaluator and feature calculator are included. The translator follows the desk conventions of Rule Language §1.7: it protects quoted values, value lists, boundary phrases and parentheses, splits the condition into an all/any/not tree, and recognises each leaf's keyword (features are matched by what they count, their event kinds, window, filter and whether the current event counts). A leaf that matches no keyword reads an undefined (always missing) fact instead of failing the ruleset. Hidden nights use other wording, so extend the recognisers when a new phrasing turns up.
- No AI service/API is required by this implementation.

<<<<<<< Updated upstream
## Deploy on Render

All state of a night lives in the memory of one process, so the service
must run as **one always-running instance**. Serverless hosting does not
work: on Vercel, 93 of 100 concurrent requests across 5 nights got
`400 UNKNOWN_SESSION`, because each burst started fresh instances that had
never seen the night's `SESSION_START`.

1. On render.com: **New → Blueprint**, pick this repository. Render reads
   `render.yaml` (Python 3.12, `uvicorn main:app --workers 1`, health check
   `/health`, Singapore region, one instance).
2. Wait for the deploy, then check `https://<service>.onrender.com/health`
   returns `{"status":"ok"}`.
3. Keep it awake. The free plan stops after 15 minutes without traffic and
   then needs about a minute to wake, longer than the grader's 8 s request
   limit, and a restart loses any night in progress. Either switch the
   service to the paid *Starter* plan (always on), or add a free monitor
   (for example UptimeRobot, HTTP, every 5 minutes) on `/health` and leave
   it running until 12 December, 10:00 PM.
4. Replay Night 0 against the live URL:

   ```powershell
   $env:NIGHT_WATCH_URL="https://<service>.onrender.com"; python check_night0.py
   ```

Never run more than one worker or instance: a second one would not see the
first one's nights.
=======
## Deployment

- Public API base URL: <https://night-watch-uy1n.onrender.com>
- Health check: <https://night-watch-uy1n.onrender.com/health>
- Decision endpoint: `POST https://night-watch-uy1n.onrender.com/decide`

Use the public API base URL when submitting the service. Keep the health check available throughout evaluation.
>>>>>>> Stashed changes

## Before deployment

Create a new GitHub repository after the problem release, commit the work during the contest, deploy this service to a public HTTPS host, and keep it available throughout evaluation. Add the deployed URL and commit hash to the submission. AI coding assistants used: OpenAI Codex and Claude.
