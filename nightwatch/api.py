from __future__ import annotations

import asyncio
import copy
import json
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .engine import Night, ack
from .rules import compile_rules
from .schemas import MONEY, validate

app = FastAPI(title="Night Watch", version="1.0.0")

NIGHTS: dict[str,Night]={}
NIGHTS_LOCK=asyncio.Lock()

@app.get("/health")
async def health(): return {"status":"ok"}

@app.post("/decide")
async def decide(request:Request):
    try: event=await request.json()
    except Exception: return JSONResponse({"error":"MALFORMED_JSON"},status_code=400)
    err=validate(event)
    if err: return JSONResponse({"error":err},status_code=400)
    sid=event["session_id"]; typ=event["type"]
    if typ=="SESSION_START":
        if event["seq"]!=1: return JSONResponse({"error":"INVALID_FIELD"},status_code=400)
        c=event["config"]
        for k in ("night_start","night_end","hold_capacity_per_hour","gap_timeout_ms","accounts","rules"):
            if k not in c or c[k] is None: return JSONResponse({"error":"MISSING_FIELD"},status_code=400)
        try:
            balances={x["account_id"]:x["balance"] for x in c["accounts"]}
            if any(type(x.get("balance")) is not int or not isinstance(x.get("account_id"),str) or not isinstance(x.get("customer_id"),str) for x in c["accounts"]): raise ValueError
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
                old=NIGHTS[sid].responses.get(1)
                canonical=json.dumps(event,sort_keys=True,separators=(",",":"),ensure_ascii=False)
                return JSONResponse(old[1] if old and old[2]==canonical else {"error":"PAYLOAD_MISMATCH"},status_code=200 if old and old[2]==canonical else 409)
            n=Night(sid,c,balances,default,rules,int(c["gap_timeout_ms"]),int(c["hold_capacity_per_hour"]))
            NIGHTS[sid]=n
            response=ack(); canonical=json.dumps(event,sort_keys=True,separators=(",",":"),ensure_ascii=False)
            n.responses[1]=(422 if compilation_failed else 200,response,canonical); n.history[1]=copy.deepcopy(event); n.next_seq=2
        return JSONResponse({"error":"COMPILATION_FAILED"} if compilation_failed else response,status_code=422 if compilation_failed else 200)
    night=NIGHTS.get(sid)
    if not night: return JSONResponse({"error":"UNKNOWN_SESSION"},status_code=400)
    if typ in MONEY:
        if event["account_id"] not in night.balances: return JSONResponse({"error":"UNKNOWN_ACCOUNT"},status_code=400)
        if typ=="TRANSFER" and event["rail"]=="INTERNAL" and event["counterparty"]["account_id"] not in night.balances: return JSONResponse({"error":"UNKNOWN_ACCOUNT"},status_code=400)
    return await _as_response(night,event)

async def _as_response(night,event):
    status,body=await night.enqueue(event)
    return JSONResponse(body,status_code=status)
