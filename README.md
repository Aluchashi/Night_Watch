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
- `nightwatch/schemas.py`: event constants and request validation.
- `nightwatch/features.py`: history-based feature calculations.
- `nightwatch/parser.py`: translates the desk's English rule texts into compiled rules (outcome, all/any/not tree, fact/op/value leaves).
- `nightwatch/rules.py`: built-in facts, rule evaluation and the `facts` block of responses.
- `nightwatch/engine.py`: per-night ordering, ledger, holds and account state.
- `check_night0.py`: replays the supplied sample against the running API.

## Replay the supplied Night 0 JSON

With the API running on `http://127.0.0.1:8000`, run:

```powershell
python check_night0.py
```

The checker replays the seven deliveries, sends the out-of-order wave concurrently, and compares HTTP status and response JSON with the fixture's expected values.

## Current implementation notes

- Event validation and the documented response/error envelopes are implemented.
- Sessions are isolated; event requests are buffered and processed in sequence with the configured gap timeout. Repeated events return the stored response.
- The ledger handles incoming and outgoing money, internal transfers, analyst verdicts, hold capacity and account freezes.
- A deterministic English rule-text translator (`nightwatch/parser.py`), rule evaluator and feature calculator are included. The translator follows the desk conventions of Rule Language §1.7: it protects quoted values, value lists, boundary phrases and parentheses, splits the condition into an all/any/not tree, and recognises each leaf's keyword (features are matched by what they count, their event kinds, window, filter and whether the current event counts). A leaf that matches no keyword reads an undefined (always missing) fact instead of failing the ruleset. Hidden nights use other wording, so extend the recognisers when a new phrasing turns up.
- No AI service/API is required by this implementation.

## Before deployment

Create a new GitHub repository after the problem release, commit the work during the contest, deploy this service to a public HTTPS host, and keep it available throughout evaluation. Add the deployed URL and commit hash to the submission. Include all AI tools used in the README if any are added later.
