from __future__ import annotations

import asyncio
import copy
import json

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .engine import Night, ack
from .ordering import canonical_payload
from .rules import compile_rules
from .validation import MONEY, validate

app = FastAPI(title="Night Watch", version="1.0.0")

NIGHTS: dict[str,Night]={}
NIGHTS_LOCK=asyncio.Lock()

@app.get("/")
async def root():
    return {"name": "Night Watch API", "status": "ok", "health": "/health", "docs": "/docs"}

@app.get("/health")
async def health(): return {"status":"ok"}

@app.post("/decide")
async def decide(request:Request):
    """Decide one delivery.

    A validation failure answers 400 and never changes session state and
    never consumes a sequence number.  A rule set that cannot be compiled
    answers 422; the sequence number is consumed because the delivery
    itself was well formed.
    """
    try: event=await request.json()
    except Exception: return JSONResponse({"error":"MALFORMED_JSON"},status_code=400)
    err=validate(event)
    if err: return JSONResponse({"error":err},status_code=400)
    sid=event["session_id"]; typ=event["type"]
    if typ=="SESSION_START":
        if event["seq"]!=1: return JSONResponse({"error":"INVALID_FIELD"},status_code=400)
        c=event["config"]
        try:
            balances={x["account_id"]:x["balance"] for x in c["accounts"]}
            rules=compile_rules(c["rules"]); default=c["rules"]["default"]
        except Exception:
            # Failed compilation still creates an initialized night without active rules.
            try:
                balances={x["account_id"]:x["balance"] for x in c["accounts"]}; default=c["rules"]["default"]
                rules=[]; compilation_failed=True
            except Exception: return JSONResponse({"error":"INVALID_FIELD"},status_code=400)
        else: compilation_failed=False
        async with NIGHTS_LOCK:
            if sid in NIGHTS:
                # A repeated start replays the stored answer; a different
                # payload for the same sequence number is a conflict.
                old=NIGHTS[sid].stream.responses.get(1)
                canonical=canonical_payload(event)
                if old and NIGHTS[sid].stream.payloads.get(1)==canonical:
                    return JSONResponse(old[1],status_code=old[0])
                return JSONResponse({"error":"PAYLOAD_MISMATCH"},status_code=409)
            n=Night(sid,c,balances,default,rules,int(c["gap_timeout_ms"]),int(c["hold_capacity_per_hour"]))
            NIGHTS[sid]=n
            response=ack(); canonical=canonical_payload(event)
            body={"error":"COMPILATION_FAILED"} if compilation_failed else response
            n.stream.remember(1,422 if compilation_failed else 200,body,canonical)
            n.stream.payloads[1]=canonical
            n.history[1]=copy.deepcopy(event); n.stream.next_seq=2
        return JSONResponse(body,status_code=422 if compilation_failed else 200)
    night=NIGHTS.get(sid)
    if not night: return JSONResponse({"error":"UNKNOWN_SESSION"},status_code=400)
    if typ in MONEY:
        if event["account_id"] not in night.balances: return JSONResponse({"error":"UNKNOWN_ACCOUNT"},status_code=400)
        if typ=="TRANSFER" and event["rail"]=="INTERNAL" and event["counterparty"]["account_id"] not in night.balances:
            return JSONResponse({"error":"UNKNOWN_ACCOUNT"},status_code=400)
    return await _as_response(night,event)

async def _as_response(night,event):
    status,body=await night.enqueue(event)
    return JSONResponse(body,status_code=status)
