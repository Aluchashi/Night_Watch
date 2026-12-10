from __future__ import annotations

import asyncio
import copy
import json

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .engine import Night, ack
from .frontend import HTML_PAGE
from .ordering import canonical_payload
from .rules import compile_rules
from .validation import MONEY, validate

app = FastAPI(title="Night Watch", version="1.1.0")

NIGHTS: dict[str, Night] = {}
NIGHTS_LOCK = asyncio.Lock()
# A finished night is kept for a while so late duplicates still get their stored answer.
NIGHT_RETENTION_S = 30 * 60


@app.get("/")
async def root():
    return HTMLResponse(HTML_PAGE)


@app.get("/health")
async def health():
    return {"status": "ok"}


def _forget(sid: str, night: Night) -> None:
    if NIGHTS.get(sid) is night:
        del NIGHTS[sid]


@app.post("/decide")
async def decide(request: Request):
    try:
        return await _decide(request)
    except Exception:
        # Last line of defence: a JSON error, never a plain-text 500.  Engine
        # errors on valid events are already answered (and stored) inside the
        # ordered stream, so anything reaching here came from a malformed body.
        return JSONResponse({"error": "INVALID_FIELD"}, status_code=400)


async def _decide(request: Request):
    """Decide one delivery.

    A validation failure answers 400 and never changes session state and
    never consumes a sequence number.  A rule set that cannot be compiled
    answers 422; the sequence number is consumed because the delivery
    itself was well formed.
    """
    try:
        event = json.loads(await request.body())
    except Exception:
        return JSONResponse({"error": "MALFORMED_JSON"}, status_code=400)
    err = validate(event)
    if err:
        return JSONResponse({"error": err}, status_code=400)
    sid = event["session_id"]
    typ = event["type"]
    if typ == "SESSION_START":
        return await _start(event)
    night = NIGHTS.get(sid)
    if not night:
        return JSONResponse({"error": "UNKNOWN_SESSION"}, status_code=400)
    if typ in MONEY:
        if event["account_id"] not in night.balances:
            return JSONResponse({"error": "UNKNOWN_ACCOUNT"}, status_code=400)
        if typ == "TRANSFER" and event["rail"] == "INTERNAL" and event["counterparty"]["account_id"] not in night.balances:
            return JSONResponse({"error": "UNKNOWN_ACCOUNT"}, status_code=400)
    status, body = await night.enqueue(event)
    if typ == "SESSION_END" and night.ended:
        asyncio.get_running_loop().call_later(NIGHT_RETENTION_S, _forget, sid, night)
    return JSONResponse(body, status_code=status)


async def _start(event: dict) -> JSONResponse:
    sid = event["session_id"]
    if event["seq"] != 1:
        return JSONResponse({"error": "INVALID_FIELD"}, status_code=400)
    canonical = canonical_payload(event)
    async with NIGHTS_LOCK:
        existing = NIGHTS.get(sid)
        if existing:
            # A repeated start replays the stored answer (422 included); a
            # different payload for the same sequence number is a conflict.
            old = existing.stream.responses.get(1)
            if old and existing.stream.payloads.get(1) == canonical:
                return JSONResponse(old[1], status_code=old[0])
            return JSONResponse({"error": "PAYLOAD_MISMATCH"}, status_code=409)
        c = event["config"]
        balances = {a["account_id"]: a["balance"] for a in c["accounts"]}
        try:
            rules = compile_rules(c["rules"])
            status, body = 200, ack()
        except Exception:
            # The night exists with its accounts but no rules: every event gets the default.
            rules = []
            status, body = 422, {"error": "COMPILATION_FAILED"}
        default = c["rules"].get("default") if isinstance(c["rules"], dict) else None
        night = Night(sid, c, balances, default or {"decision": "APPROVE", "reason": "NONE"}, rules,
                      int(c["gap_timeout_ms"]), int(c["hold_capacity_per_hour"]))
        night.stream.remember(1, status, body, canonical)
        night.history[1] = copy.deepcopy(event)
        night.stream.next_seq = 2
        NIGHTS[sid] = night
    return JSONResponse(body, status_code=status)
