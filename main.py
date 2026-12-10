"""Night Watch reference API for the Byte City preliminary."""
from __future__ import annotations

import asyncio
import copy
import json
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI(title="Night Watch", version="1.0.0")

EVENT_FIELDS: dict[str, tuple[str, ...]] = {
    "ANALYST_VERDICT": ("ref_seq", "verdict"), "BENEFICIARY_ADD": ("customer", "beneficiary"),
    "BILL_PAY": ("customer", "account_id", "amount", "biller_category"),
    "CARD_TXN": ("customer", "account_id", "amount", "card_id", "merchant", "entry_mode"),
    "DEVICE_CHANGE": ("customer", "old_device_id", "new_device_id"),
    "LOGIN": ("customer", "device_id", "geo", "success"),
    "MFS_CASHOUT": ("customer", "account_id", "amount", "agent_id", "geo"),
    "PASSWORD_RESET": ("customer", "device_id", "method"),
    "REMITTANCE_IN": ("customer", "account_id", "amount", "source_country"),
    "RULES_UPDATE": ("rules",), "SALARY_CREDIT": ("customer", "account_id", "amount", "source"),
    "SESSION_END": (), "SESSION_START": ("config",), "SIM_SWAP": ("customer",),
    "TRANSFER": ("customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty"),
}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY = MONEY_OUT | MONEY_IN
OUT_TYPES = MONEY_OUT
REASONS = {"NONE", "ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING", "DORMANT_REACTIVATION"}
CUSTOMER_FIELDS = {"id": str, "segment": str, "age_band": str, "account_age_days": int, "last_active_days": int, "avg_monthly_out": int, "home_geo": str}

def _path(obj: Any, dotted: str) -> Any:
    for part in dotted.split("."):
        if not isinstance(obj, dict) or part not in obj or obj[part] is None:
            return None
        obj = obj[part]
    return obj

def _dt(value: str) -> datetime:
    return datetime.fromisoformat(value)

def validate(event: Any) -> str | None:
    if not isinstance(event, dict): return "MALFORMED_JSON"
    required = ("session_id", "seq", "type", "ts", "received_at")
    if any(k not in event or event[k] is None for k in required): return "MISSING_FIELD"
    if not isinstance(event["session_id"], str) or not event["session_id"] or type(event["seq"]) is not int or event["seq"] < 1: return "INVALID_FIELD"
    if event["type"] not in EVENT_FIELDS: return "UNKNOWN_TYPE"
    try:
        for key in ("ts", "received_at"):
            if not isinstance(event[key], str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+06:00", event[key]): return "INVALID_FIELD"
            _dt(event[key])
        if _dt(event["received_at"]) < _dt(event["ts"]): return "INVALID_FIELD"
    except (ValueError, TypeError): return "INVALID_FIELD"
    typ = event["type"]
    for key in EVENT_FIELDS[typ]:
        if key not in event or event[key] is None: return "MISSING_FIELD"
    if typ == "RULES_UPDATE" and not isinstance(event["rules"], dict): return "INVALID_FIELD"
    if typ == "SESSION_START" and not isinstance(event["config"], dict): return "INVALID_FIELD"
    for key in ("customer", "counterparty", "merchant", "beneficiary"):
        if key in event and event[key] is not None and not isinstance(event[key], dict): return "INVALID_FIELD"
    if "customer" in event:
        c = event["customer"]
        if any(k not in c or c[k] is None for k in CUSTOMER_FIELDS): return "MISSING_FIELD"
        for k, t in CUSTOMER_FIELDS.items():
            if type(c[k]) is not t: return "INVALID_FIELD"
        if c["segment"] not in {"STUDENT","SALARIED","BUSINESS","ELDERLY","EXPAT_FAMILY","GENERAL"}: return "INVALID_FIELD"
        if c["age_band"] not in {"18-25","26-35","36-45","46-59","60+"}: return "INVALID_FIELD"
    nested={
        "TRANSFER":{"counterparty":{"account_id":str,"bank":str,"name":str,"first_seen":(str,type(None))}},
        "BENEFICIARY_ADD":{"beneficiary":{"account_id":str,"bank":str,"name":str}},
        "CARD_TXN":{"merchant":{"id":str,"category":str,"country":str}},
    }
    for block, schema in nested.get(typ,{}).items():
        obj=event[block]
        for name,expected in schema.items():
            if name not in obj: return "MISSING_FIELD"
            value=obj[name]
            if not isinstance(value,expected) or (name=="first_seen" and value is not None and not re.fullmatch(r"\d{4}-\d\d-\d\d",value)): return "INVALID_FIELD"
    if typ in MONEY:
        if not isinstance(event["account_id"], str): return "INVALID_FIELD"
        if type(event["amount"]) is not int or event["amount"] <= 0: return "INVALID_FIELD"
    if typ == "TRANSFER" and event.get("rail") not in {"NPSB", "BEFTN", "RTGS", "INTERNAL"}: return "INVALID_FIELD"
    if typ == "CARD_TXN" and event.get("entry_mode") not in {"ONLINE", "POS"}: return "INVALID_FIELD"
    if typ == "LOGIN" and type(event.get("success")) is not bool: return "INVALID_FIELD"
    if typ == "ANALYST_VERDICT" and (type(event["ref_seq"]) is not int or event["verdict"] not in {"FRAUD", "LEGIT"}): return "INVALID_FIELD"
    string_fields={"rail","device_id","geo","memo","agent_id","card_id","entry_mode","biller_category","source","source_country","method","old_device_id","new_device_id","verdict"}
    for key in string_fields:
        if key in event and event[key] is not None and not isinstance(event[key],str): return "INVALID_FIELD"
    if "memo" in event and event["memo"] is not None and not isinstance(event["memo"],str): return "INVALID_FIELD"
    if typ=="SESSION_START":
        c=event["config"]
        for k in ("night_start","night_end","hold_capacity_per_hour","gap_timeout_ms","accounts","rules"):
            if k not in c or c[k] is None: return "MISSING_FIELD"
        if not isinstance(c["accounts"],list) or type(c["hold_capacity_per_hour"]) is not int or c["hold_capacity_per_hour"]<0 or type(c["gap_timeout_ms"]) is not int or c["gap_timeout_ms"]<0: return "INVALID_FIELD"
        for k in ("night_start","night_end"):
            if not isinstance(c[k],str): return "INVALID_FIELD"
            try: _dt(c[k])
            except ValueError: return "INVALID_FIELD"
        for account in c["accounts"]:
            if not isinstance(account,dict): return "INVALID_FIELD"
            if any(k not in account or account[k] is None for k in ("account_id","customer_id","balance")): return "MISSING_FIELD"
            if not isinstance(account["account_id"],str) or not isinstance(account["customer_id"],str) or type(account["balance"]) is not int: return "INVALID_FIELD"
    if typ=="ANALYST_VERDICT" and event["ref_seq"]>=event["seq"]: return "INVALID_FIELD"
    return None

# The contest keyword table is represented as data so features are computed consistently.
@dataclass(frozen=True)
class Feature:
    kinds: tuple[str, ...]
    key: str
    window: int | None = None
    agg: str = "count"
    include_current: bool = False
    filt: str | None = None

FEATURES: dict[str, Feature] = {}
def add(names: str, kinds: tuple[str, ...], key: str, window: int | None = None, agg: str = "count", current: bool = False, filt: str | None = None):
    for n in names.split(): FEATURES[n] = Feature(kinds, key, window, agg, current, filt)

add("agents_90m", ("MFS_CASHOUT",), "account_id", 90, "distinct:event.agent_id", True)
add("bills_20m", ("BILL_PAY",), "account_id", 20)
add("card_30m", ("CARD_TXN",), "card_id", 30)
add("card_cnt_5m", ("CARD_TXN",), "card_id", 5)
add("card_count_10m", ("CARD_TXN",), "card_id", 10)
add("card_max_120m", ("CARD_TXN",), "card_id", 120, "max", True)
add("card_max_30m", ("CARD_TXN",), "card_id", 30, "max")
add("card_txn_15m", ("CARD_TXN",), "card_id", 15)
add("cash_count_60m", ("MFS_CASHOUT",), "customer.id", 60)
add("cash_max_45m", ("MFS_CASHOUT",), "account_id", 45, "max")
add("cashouts_10m", ("MFS_CASHOUT",), "account_id", 10)
add("cp_senders_30m", ("TRANSFER",), "counterparty.account_id", 30, "distinct:account_id", True)
add("cust_amt_60m", ("TRANSFER", "LOGIN"), "customer.id", 60, "sum:amount")
add("dev_big_60m", ("TRANSFER", "MFS_CASHOUT"), "device_id", 60, "count", False, "amount>=10000")
add("dev_fail_30m", ("LOGIN",), "device_id", 30, "count", False, "success=false")
add("dev_people_60m", ("LOGIN", "TRANSFER"), "device_id", 60, "distinct:customer.id")
add("devices_60m", ("LOGIN",), "customer.id", 60, "distinct:device_id")
add("failed_25m", ("LOGIN",), "customer.id", 25, "count", False, "success=false")
for w in (20, 30, 45, 60): add(f"failed_logins_{w}m", ("LOGIN",), "customer.id", w, "count", False, "success=false")
add("last_memo", ("TRANSFER",), "account_id", None, "last:memo")
add("last_out_memo", ("TRANSFER", "MFS_CASHOUT"), "account_id", None, "last:memo")
add("last_reset_method", ("PASSWORD_RESET",), "customer.id", None, "last:method")
for f, kind, key in (("mins_since_device_change","DEVICE_CHANGE","customer.id"),("mins_since_fail","LOGIN","customer.id"),("mins_since_login","LOGIN","customer.id"),("mins_since_out","TRANSFER|MFS_CASHOUT|CARD_TXN|BILL_PAY","account_id"),("mins_since_reset","PASSWORD_RESET","customer.id"),("mins_since_sim_swap","SIM_SWAP","customer.id")):
    add(f, tuple(kind.split("|")), key, None, "since:"+f)
add("new_device", ("DEVICE_CHANGE",), "customer.id", None, "last:new_device_id")
add("out_cnt_60m", tuple(OUT_TYPES), "account_id", 60)
for w in (10,15,20,25,30): add(f"out_count_{w}m", tuple(OUT_TYPES), "account_id", w)
add("out_new_sum_90m", ("TRANSFER",), "account_id", 90, "sum:amount", False, "counterparty.first_seen_missing")
add("out_sum_30m_inc", tuple(OUT_TYPES), "account_id", 30, "sum:amount", True)
for w in (15,30,60,90): add(f"out_sum_{w}m", tuple(OUT_TYPES), "account_id", w, "sum:amount")
add("payers_60m", ("TRANSFER",), "counterparty.account_id", 60, "distinct:account_id")
add("senders_15m", ("TRANSFER",), "counterparty.account_id", 15, "distinct:account_id", True)
add("senders_to_cp_60m", ("TRANSFER",), "counterparty.account_id", 60, "distinct:account_id", True)
add("small_card_10m", ("CARD_TXN",), "card_id", 10, "count", False, "amount<=100")
add("tr_max_60m", ("TRANSFER",), "account_id", 60, "max")

def _event_key(event: dict, path: str) -> Any:
    if path.startswith("customer."): return _path(event, "customer."+path.split(".",1)[1])
    return _path(event, path)

def feature_value(name: str, current: dict, history: list[dict]) -> Any:
    spec = FEATURES.get(name)
    if not spec: return None
    key = _event_key(current, spec.key)
    if key is None: return None
    now = _dt(current["ts"])
    rows = []
    for e in history:
        if e.get("type") not in spec.kinds or _event_key(e, spec.key) != key: continue
        if e["seq"] == current["seq"] and not spec.include_current: continue
        age = (now - _dt(e["ts"])).total_seconds() / 60
        if age < 0 or (spec.window is not None and age > spec.window): continue
        if spec.filt == "success=false" and e.get("success") is not False: continue
        if spec.filt == "amount>=10000" and not (isinstance(e.get("amount"), int) and e["amount"] >= 10000): continue
        if spec.filt == "amount<=100" and not (isinstance(e.get("amount"), int) and e["amount"] <= 100): continue
        if spec.filt == "counterparty.first_seen_missing" and _path(e,"counterparty.first_seen") is not None: continue
        rows.append(e)
    agg = spec.agg
    if agg.startswith("distinct:"):
        vals = {_event_key(e, agg.split(":",1)[1]) for e in rows}
        vals.discard(None); return len(vals)
    if agg.startswith("sum:"): return sum(e[agg.split(":",1)[1]] for e in rows if type(e.get(agg.split(":",1)[1])) is int)
    if agg == "max": return max((e["amount"] for e in rows if type(e.get("amount")) is int), default=None)
    if agg.startswith("last:"):
        if not rows: return None
        latest = max(rows, key=lambda e: e["seq"])
        return latest.get(agg.split(":",1)[1])
    if agg.startswith("since:"):
        if agg.endswith("mins_since_fail"): rows=[e for e in rows if e.get("success") is False]
        if agg.endswith("mins_since_login"): rows=[e for e in rows if e.get("success") is True]
        if not rows: return None
        return int((now-_dt(max(rows,key=lambda e:e["seq"])["ts"])).total_seconds()//60)
    return len(rows)

def _aliases() -> dict[str, str]:
    """Phrase inventory for the documented desk vocabulary."""
    a: dict[str,str] = {}
    def put(key: str, *phrases: str):
        for p in phrases: a[p.lower()] = key
    put("event.amount", "the amount", "this amount", "the transaction amount")
    put("event.type", "the event type", "this event's type")
    put("event.type", "this is a login", "this is a device change", "this is a sim swap", "this is a password reset", "this is a beneficiary add", "this is a transfer", "this is an mfs cash-out", "this is a card payment", "this is a bill payment", "this is a salary credit", "this is an incoming remittance", "this is an analyst verdict")
    put("event.verdict", "the analyst's verdict", "whether the analysts said fraud or legit")
    put("event.account_id", "the account", "this account", "the customer's account")
    put("event.customer.segment", "the customer's segment", "the customer segment")
    put("event.customer.segment", "student customers", "salaried customers", "business customers", "elderly customers", "expat family customers", "general customers", "the customer is elderly", "the customer is salaried", "the customer is a student", "the customer is a business")
    put("event.customer.age_band", "the customer's age band", "the customer's age")
    put("event.customer.account_age_days", "the age of the account in days", "days since the account was opened")
    put("event.customer.last_active_days", "days since the customer was last active", "the customer's days of inactivity")
    put("event.customer.avg_monthly_out", "the customer's average monthly outgoing amount", "the average monthly outgoing amount")
    put("event.customer.home_geo", "the customer's usual city or district", "the customer's home city")
    put("event.geo", "the city or district where this event was made", "the location of this event", "the city where this event was made")
    put("event.device_id", "the device used", "this device")
    put("event.rail", "the transfer rail", "the rail")
    put("event.memo", "the memo", "the customer's memo")
    put("event.counterparty.account_id", "the payee's account", "the payee account")
    put("event.counterparty.bank", "the payee's bank")
    put("event.counterparty.name", "the payee's name")
    put("event.counterparty.first_seen", "the date the customer first paid this payee", "the payee first-seen date")
    put("event.agent_id", "the mfs agent", "the agent")
    put("event.card_id", "the card", "the card used")
    put("event.merchant.id", "the merchant", "the merchant id")
    put("event.merchant.category", "the merchant category", "what the merchant sells")
    put("event.merchant.country", "the merchant's country")
    put("event.entry_mode", "the card entry mode", "how the card was used")
    put("event.biller_category", "the biller category", "the kind of bill")
    put("event.source", "the salary source", "who paid the salary")
    put("event.source_country", "the remittance source country", "where the remittance came from")
    put("event.success", "whether the login succeeded", "whether the login worked", "the login's success")
    put("event.old_device_id", "the old device")
    put("event.new_device_id", "the new device")
    put("event.method", "the password reset method", "how the password was reset")
    put("event.beneficiary.account_id", "the beneficiary account", "the account saved as a beneficiary")
    put("event.beneficiary.bank", "the beneficiary's bank")
    put("event.beneficiary.name", "the beneficiary's name")
    put("account.balance", "the available balance", "the balance available before this event", "what the customer could still spend")
    put("txn.hour", "the hour of the day in dhaka", "the hour in dhaka")
    put("txn.geo_is_home", "whether the event's location is the customer's home location", "whether the location is home")
    put("txn.amount_pct_of_monthly_avg", "the amount as a percentage of the average monthly outgoing amount", "the amount's percentage of the monthly average")
    put("counterparty.is_new", "whether this is a new payee", "whether the customer has ever paid this payee", "whether the payee is new")
    put("counterparty.is_new", "a payee they have never paid before", "a payee the customer has never paid before", "a payee this customer has never paid before", "the customer has never paid this payee before")
    put("counterparty.first_seen_days", "days ago the customer first paid this payee", "how many days ago the payee was first paid")
    put("counterparty.confirmed_fraud", "whether this payee is confirmed as a fraudster", "whether analysts confirmed this payee as fraud")
    put("counterparty.mins_since_beneficiary_add", "minutes since this payee was added as a beneficiary", "how many minutes since the customer added this payee")
    # Feature aliases assembled from the exact keyword definitions and common syntax.
    for name, spec in FEATURES.items():
        label = name.replace("_", " ").replace("m", " minutes")
        put("f."+name, "the "+label, "the number of "+label, "the count of "+label)
    put("f.out_count_10m", "the number of outgoing payments from this account in the 10 minutes before this one", "outgoing payments from the same account in the 10 minutes before this one")
    put("f.out_count_15m", "the number of outgoing payments from this account in the 15 minutes before this one")
    put("f.out_count_20m", "the number of outgoing payments from this account in the 20 minutes before this one")
    put("f.out_count_25m", "the number of outgoing payments from this account in the 25 minutes before this one")
    put("f.out_count_30m", "the number of outgoing payments from this account in the 30 minutes before this one")
    for w in (10,15,20,25,30):
        put(f"f.out_count_{w}m", f"outgoing payments in the {w} minutes before this one", f"outgoing payments in the {w} minutes before this event", f"outgoing payments in the last {w} minutes", f"outgoing payments (transfers, mfs cash-outs, card payments or bill payments) in the {w} minutes before this one", f"outgoing payments (transfers, mfs cash-outs, card payments or bill payments) in the {w} minutes before this event", f"outgoing payment (a transfer, mfs cash-out, card payment or bill payment) in the {w} minutes before this one", f"outgoing payments (a transfer, mfs cash-out, card payment or bill payment) in the {w} minutes before this one")
    put("f.failed_logins_45m", "the number of failed logins in the 45 minutes before this event", "failed to log in")
    put("f.mins_since_sim_swap", "minutes since the customer's sim was swapped", "the minutes since the sim swap", "the customer's latest sim swap")
    put("f.mins_since_sim_swap", "the customer's sim was swapped", "their sim was swapped", "the sim was swapped")
    put("f.failed_logins_30m", "the number of failed logins in the 30 minutes before this event")
    put("f.failed_logins_60m", "the number of failed logins in the 60 minutes before this event")
    put("f.failed_logins_20m", "the number of failed logins in the 20 minutes before this event")
    put("f.out_sum_30m", "the total amount of outgoing payments in the 30 minutes before this one")
    return a

ALIASES = _aliases()
FACT_KEYS = set(ALIASES.values()) | {"event.type", "event.customer.id"}

def _resolve_fact(text: str) -> str | None:
    low = text.lower()
    # Prefer the longest semantic phrase; this avoids matching a shorter phrase inside a longer one.
    for phrase, key in sorted(ALIASES.items(), key=lambda x: len(x[0]), reverse=True):
        if phrase in low: return key
    # Exact event fields and feature names are not spoken as code names; unknown mentions stay missing.
    return None

def _get_fact(key: str, event: dict, session: "Night") -> Any:
    if key.startswith("event."): return _path(event, key[6:])
    if key.startswith("f."): return feature_value(key[2:], event, list(session.history.values()) + [event])
    if key == "account.balance": return session.balances.get(event.get("account_id"))
    if key == "txn.hour": return _dt(event["ts"]).hour
    if key == "txn.geo_is_home":
        return event.get("geo") == _path(event,"customer.home_geo") if "geo" in event else None
    if key == "txn.amount_pct_of_monthly_avg":
        avg = _path(event,"customer.avg_monthly_out")
        return (event["amount"]*100)//max(1,avg) if event.get("type") in MONEY_OUT and type(avg) is int else None
    if key == "counterparty.is_new": return event.get("counterparty",{}).get("first_seen") is None if event["type"] == "TRANSFER" else None
    if key == "counterparty.first_seen_days":
        fs=event.get("counterparty",{}).get("first_seen")
        if event["type"] != "TRANSFER" or not fs: return None
        return (_dt(event["ts"]).date()-datetime.fromisoformat(fs).date()).days
    if key == "counterparty.confirmed_fraud": return event["counterparty"]["account_id"] in session.confirmed_fraud if event["type"]=="TRANSFER" else None
    if key == "counterparty.mins_since_beneficiary_add":
        if event["type"] != "TRANSFER": return None
        cp=event["counterparty"]["account_id"]
        prev=[e for e in session.history.values() if e["type"]=="BENEFICIARY_ADD" and e["customer"]["id"]==event["customer"]["id"] and e["beneficiary"]["account_id"]==cp]
        return int((_dt(event["ts"])-_dt(max(prev,key=lambda x:x["seq"])["ts"])).total_seconds()//60) if prev else None
    return None

def _literal(s: str) -> Any:
    s=s.strip()
    if s.startswith('"') and s.endswith('"'): return s[1:-1]
    if s == "null": return None
    if s == "true": return True
    if s == "false": return False
    if re.fullmatch(r"-?\d+",s): return int(s)
    return s

def _condition_for_clause(clause: str) -> dict | None:
    key = _resolve_fact(clause)
    if not key: return None
    # Locate a quoted literal, enum, boolean, null, or numeric threshold after the fact phrase.
    quoted=re.findall(r'"((?:\\.|[^"\\])*)"',clause)
    nums=re.findall(r'(?<![\w])(-?\d+)(?![\w])',clause)
    low=clause.lower()
    if key == "counterparty.is_new" and re.search(r"never paid (?:this payee|before)",low):
        return {"fact":key,"op":"eq","value":True}
    enum_values={
        "event.customer.segment":{"student":"STUDENT","salaried":"SALARIED","business":"BUSINESS","elderly":"ELDERLY","expat family":"EXPAT_FAMILY","general":"GENERAL"},
        "event.customer.age_band":{"18-25":"18-25","26-35":"26-35","36-45":"36-45","46-59":"46-59","60 or more":"60+","60+":"60+"},
        "event.rail":{"npsb":"NPSB","beftn":"BEFTN","rtgs":"RTGS","internal":"INTERNAL"},
        "event.entry_mode":{"online":"ONLINE","pos":"POS"},
        "event.type":{"login":"LOGIN","device change":"DEVICE_CHANGE","sim swap":"SIM_SWAP","password reset":"PASSWORD_RESET","beneficiary add":"BENEFICIARY_ADD","transfer":"TRANSFER","mfs cash-out":"MFS_CASHOUT","card payment":"CARD_TXN","bill payment":"BILL_PAY","salary credit":"SALARY_CREDIT","incoming remittance":"REMITTANCE_IN","analyst verdict":"ANALYST_VERDICT"},
        "event.verdict":{"fraud":"FRAUD","legit":"LEGIT"},
    }
    if key in enum_values and not nums and not quoted:
        for phrase,value in sorted(enum_values[key].items(),key=lambda x:len(x[0]),reverse=True):
            if phrase in low: return {"fact":key,"op":"eq","value":value}
    if not nums and not quoted and re.search(r"\b(true|false|null)\b",low):
        raw="true" if re.search(r"\btrue\b",low) else "false" if re.search(r"\bfalse\b",low) else "null"
        return {"fact":key,"op":"eq","value":_literal(raw)}
    if "is missing or null" in low: return {"fact":key,"op":"is_missing"}
    if "is not equal to" in low or "is something other than" in low:
        value=quoted[-1] if quoted else ("null" if " null" in low else "true" if " true" in low else "false" if " false" in low else nums[-1] if nums else None)
        return {"fact":key,"op":"neq","value":_literal(value)} if value is not None else None
    if "is none of" in low or "is not one of" in low:
        return {"fact":key,"op":"not_in","value":quoted}
    if "is one of" in low or "one of these" in low:
        vals=quoted
        if not vals and nums: vals=[int(n) for n in nums]
        return {"fact":key,"op":"in","value":vals}
    if "contains any of these" in low:
        return {"fact":key,"op":"contains_any","value":quoted}
    if not nums and not quoted and not re.search(r"\b(true|false|null)\b",low): return None
    if re.search(r"\b(or less|at most|no more than|less than or equal to)\b",low): op="lte"
    elif re.search(r"\b(or more|at least|more than or equal to)\b",low): op="gte"
    elif re.search(r"\bmore than\b",low): op="gt"
    elif re.search(r"\bless than\b",low): op="lt"
    elif "is equal to" in low or "equals" in low or "equal to" in low: op="eq"
    else: op="eq"
    raw=quoted[-1] if quoted else ("true" if re.search(r"\btrue\b",low) else "false" if re.search(r"\bfalse\b",low) else "null" if re.search(r"\bnull\b",low) else nums[-1] if nums else None)
    if raw is None: return None
    return {"fact":key,"op":op,"value":_literal(raw)}

def compile_text(text: str, rule: dict) -> dict:
    if not isinstance(text,str): raise ValueError("text")
    low=text.lower()
    # Determine the complete outcome and stop semantics.
    decision = "APPROVE" if re.search(r"\bapprove it\b",low) else "HOLD" if re.search(r"\bhold it\b",low) else "DECLINE" if re.search(r"\bdecline it\b",low) else None
    if not decision: raise ValueError("decision")
    reason="NONE"
    for phrase,code in (("account takeover","ACCOUNT_TAKEOVER"),("mule activity","MULE_ACTIVITY"),("social engineering scam","SOCIAL_ENGINEERING_SCAM"),("card testing","CARD_TESTING"),("dormant reactivation","DORMANT_REACTIVATION")):
        if phrase in low: reason=code; break
    freeze="freeze the account" in low
    stop="don't check any further rules" in low or "do not check any further rules" in low
    # Remove outcome sentences and parse condition comparisons. Most desk prose uses one predicate per clause.
    cond_text=text.strip()
    if re.match(r"^(?:approve it|hold it(?: for the analysts)?|decline it)\b",cond_text,re.I):
        cond_text=re.sub(r"^(?:approve it|hold it(?: for the analysts)?|decline it).*?\bwhen\b", "", cond_text, flags=re.I|re.S)
    else:
        cond_text=re.sub(r"\b(?:then\s+)?(?:approve it|hold it(?: for the analysts)?|decline it)\b.*$", "", cond_text, flags=re.I|re.S)
    cond_text=re.sub(r"^(?:if\s+|when\s+)","",cond_text.strip(),flags=re.I)
    # Rule descriptions in this challenge connect clauses with explicit and/or phrases.
    cond_text=re.sub(r"\b(?:and on top of both of those|and on top of that|on top of both of those|and then)\b"," and ",cond_text,flags=re.I)
    cond_text=re.sub(r"\b(?:either|one of these|any one of these)\b", "",cond_text,flags=re.I)
    cond_text=re.sub(r"\b(?:both|all of these|three things|two things|these things)\b", "",cond_text,flags=re.I)
    cond_text=re.sub(r"\b(?:the customer's|customer's)\b", "the customer's",cond_text,flags=re.I)
    cond_text=re.sub(r"\b(?:then|and finally)\b", " and ",cond_text,flags=re.I)
    # Extract recognized facts and divide at top-level natural conjunctions. Parenthetical examples are retained as text.
    # A condition leaf is translated from the shortest surrounding phrase containing a recognized fact and operator.
    matches=[]
    for phrase,key in sorted(ALIASES.items(),key=lambda x:len(x[0]),reverse=True):
        for m in re.finditer(re.escape(phrase),cond_text,re.I):
            if any(a<=m.start()<b for a,b,_ in matches): continue
            matches.append((m.start(),m.end(),key))
    matches.sort()
    leaves=[]
    for i,(start,end,key) in enumerate(matches):
        left=max(cond_text.rfind(" and ",0,start),cond_text.rfind(" or ",0,start),cond_text.rfind(":",0,start),cond_text.rfind(",",0,start))+1
        candidates=[x for x in (cond_text.find(" and ",end),cond_text.find(" or ",end),cond_text.find(",",end)) if x>=0]
        right=min(candidates) if candidates else len(cond_text)
        frag=cond_text[left:right].strip(" ,;:.\n")
        c=_condition_for_clause(frag)
        if c is None:
            # Use remainder to the next recognized fact when punctuation does not separate it.
            right2=matches[i+1][0] if i+1<len(matches) else len(cond_text)
            c=_condition_for_clause(cond_text[left:right2].strip(" ,;:.\n"))
        if c: leaves.append((start,end,c))
    if not leaves: raise ValueError("condition")
    # Reconstruct explicit and/or tree for the common natural forms. Preserve a flat all unless 'either/or' is present.
    conds=[x[2] for x in leaves]
    between=[cond_text[leaves[i][1]:leaves[i+1][0]].lower() for i in range(len(leaves)-1)]
    if len(conds)==1: when=conds[0]
    elif any(re.search(r"\bor\b",x) for x in between):
        groups=[]; current=[conds[0]]; outer=[]
        for sep,c in zip(between,conds[1:]):
            if re.search(r"\bor\b",sep): current.append(c)
            else:
                groups.append({"any":current} if len(current)>1 else current[0]); current=[c]
        groups.append({"any":current} if len(current)>1 else current[0])
        when={"all":groups} if len(groups)>1 else groups[0]
    else: when={"all":conds}
    # Negation is only accepted in the published explicit form.
    if re.search(r"it is not the case that",cond_text,re.I): when={"not":when}
    return {"id":rule["id"],"priority":rule["priority"],"when":when,
            "then":{"decision":decision,"reason":reason,"freeze":freeze},"stop":stop}

def compile_rules(ruleset: dict) -> list[dict]:
    compiled=[]
    for r in sorted(ruleset["rules"],key=lambda x:(x["priority"],x["id"])):
        if r["enabled"]: compiled.append(compile_text(r["text"],r))
    return compiled

def _leaf(cond: dict, event: dict, night: "Night") -> bool:
    if "all" in cond: return all(_leaf(x,event,night) for x in cond["all"])
    if "any" in cond: return any(_leaf(x,event,night) for x in cond["any"])
    if "not" in cond: return not _leaf(cond["not"],event,night)
    key=cond["fact"]; value=_get_fact(key,event,night); op=cond["op"]
    if op=="is_missing": return value is None
    target=cond.get("value")
    if value is None: return False
    if op in ("eq","neq"):
        equal=type(value) is type(target) and value==target
        return equal if op=="eq" else not equal
    if op in ("in","not_in"):
        ok=any(type(value) is type(v) and value==v for v in target)
        return ok if op=="in" else not ok
    if op=="contains_any":
        if not isinstance(value,str): return False
        hay=unicodedata.normalize("NFC",value).lower()
        return any(isinstance(v,str) and unicodedata.normalize("NFC",v).lower() in hay for v in target)
    if type(value) is not int or type(target) is not int: return False
    return {"gt":value>target,"gte":value>=target,"lt":value<target,"lte":value<=target}.get(op,False)

def evaluate(event: dict, night: "Night") -> tuple[dict,list[dict]]:
    matched=[]; reasons=[]; decision=night.default.get("decision","APPROVE"); reason=night.default.get("reason","NONE"); freeze_any=False
    for rule in night.rules:
        if _leaf(rule["when"],event,night):
            matched.append(rule["id"]); decision=rule["then"]["decision"]; reason=rule["then"]["reason"]
            freeze_any = freeze_any or (decision=="DECLINE" and rule["then"].get("freeze",False))
            reasons.append(reason)
            if rule["stop"]: break
    return {"decision":decision,"reason_codes":reasons or [reason],"matched_rules":matched,"freeze":freeze_any}, night.rules

def all_used_facts(rules: list[dict]) -> list[str]:
    result=[]; seen=set()
    def walk(c):
        if "fact" in c and c["fact"] not in seen:
            seen.add(c["fact"]); result.append(c["fact"])
        for k in ("all","any"):
            for x in c.get(k,[]): walk(x)
        if "not" in c: walk(c["not"])
    for r in rules: walk(r["when"])
    return result

@dataclass
class Night:
    session_id: str
    config: dict
    balances: dict[str,int]
    default: dict
    rules: list[dict]
    gap_ms: int
    capacity: int
    history: dict[int,dict]=field(default_factory=dict)
    responses: dict[int,tuple[int,dict,str]]=field(default_factory=dict)
    pending: dict[int,tuple[dict,asyncio.Future]]=field(default_factory=dict)
    next_seq: int=2
    frozen: set[str]=field(default_factory=set)
    holds: dict[int,dict]=field(default_factory=dict)
    hold_used: dict[str,int]=field(default_factory=lambda:defaultdict(int))
    confirmed_fraud: set[str]=field(default_factory=set)
    lock: asyncio.Lock=field(default_factory=asyncio.Lock)
    condition: asyncio.Condition=field(default_factory=asyncio.Condition)
    worker: asyncio.Task|None=None

    def update_rules(self, ruleset):
        self.default=ruleset["default"]
        self.rules=compile_rules(ruleset)

    async def enqueue(self,event:dict):
        seq=event["seq"]; payload=json.dumps(event,sort_keys=True,separators=(",",":"),ensure_ascii=False)
        if seq in self.responses:
            status,body,old=self.responses[seq]
            return (status,body) if old==payload else (409,{"error":"PAYLOAD_MISMATCH"})
        if seq < self.next_seq: return 409,{"error":"STALE_SEQ"}
        if seq in self.pending:
            old, fut=self.pending[seq]
            return (await asyncio.shield(fut)) if old==event else (409,{"error":"PAYLOAD_MISMATCH"})
        fut=asyncio.get_running_loop().create_future(); self.pending[seq]=(copy.deepcopy(event),fut)
        async with self.condition: self.condition.notify_all()
        if not self.worker or self.worker.done(): self.worker=asyncio.create_task(self._run())
        try: return await asyncio.wait_for(asyncio.shield(fut),timeout=7.8)
        except asyncio.TimeoutError: return 503,{"error":"PROCESSING_TIMEOUT"}

    async def _run(self):
        while self.pending:
            async with self.lock:
                if self.next_seq in self.pending:
                    e,fut=self.pending.pop(self.next_seq)
                    try: status,body=self.process(e)
                    except Exception:
                        status,body=500,{"error":"INTERNAL_ERROR"}
                    payload=json.dumps(e,sort_keys=True,separators=(",",":"),ensure_ascii=False)
                    self.responses[e["seq"]]=(status,copy.deepcopy(body),payload)
                    self.next_seq=e["seq"]+1
                    if not fut.done(): fut.set_result((status,body))
                    continue
                next_available=min(self.pending)
                wait=self.gap_ms/1000
            try:
                async with self.condition:
                    await asyncio.wait_for(self.condition.wait(),timeout=wait)
            except asyncio.TimeoutError:
                async with self.lock:
                    if self.pending and self.next_seq not in self.pending: self.next_seq=min(self.pending)

    def process(self,event:dict)->tuple[int,dict]:
        typ=event["type"]
        # A start establishes state and compiles the initial rule set.
        if typ=="RULES_UPDATE":
            try: new=compile_rules(event["rules"])
            except Exception: return 422,{"error":"COMPILATION_FAILED"}
            self.default=event["rules"]["default"]; self.rules=new
            self.history[event["seq"]]=event
            return 200,ack()
        if typ=="SESSION_END": self.history[event["seq"]]=event; return 200,ack()
        if typ=="ANALYST_VERDICT":
            self._verdict(event); self.history[event["seq"]]=event; return 200,ack()
        if typ in MONEY_IN:
            self.balances[event["account_id"]]+=event["amount"]
            body={"decision":"APPROVE","reason_codes":["NONE"],"matched_rules":[],"actions":[],"balance_after":self.balances[event["account_id"]],"explanation":"Money received and credited."}
            self.history[event["seq"]]=event; return 200,body
        if typ not in MONEY_OUT:
            self.history[event["seq"]]=event; return 200,ack()
        account=event["account_id"]; amount=event["amount"]
        if account in self.frozen:
            body=base_response("DECLINE","ACCOUNT_FROZEN",f"Account {account} is frozen.")
        elif self.balances[account] < amount:
            body=base_response("DECLINE","INSUFFICIENT_FUNDS",f"Available balance is lower than {amount}.")
        else:
            rule_result,_=evaluate(event,self)
            decision=rule_result["decision"]; reason_codes=rule_result["reason_codes"]
            dt=_dt(event["ts"]); hour=dt.strftime("%Y-%m-%dT%H")
            if decision=="HOLD" and self.hold_used[hour]>=self.capacity:
                decision="APPROVE"; reason_codes=["HOLD_CAPACITY_EXCEEDED"]
            actions=[]
            if decision=="DECLINE" and rule_result["freeze"]:
                actions=[{"type":"FREEZE","account_id":account}]; self.frozen.add(account)
            if decision=="APPROVE": self.balances[account]-=amount
            elif decision=="HOLD":
                self.balances[account]-=amount; self.hold_used[hour]+=1
                self.holds[event["seq"]]={"account_id":account,"amount":amount,"event":event,"open":True,"hour":hour}
            fact_names=[k for k in all_used_facts(self.rules) if not k.startswith("event.")]
            facts={k:_get_fact(k,event,self) for k in fact_names}
            fact_text=", ".join(f"{k}={json.dumps(v,ensure_ascii=False,separators=(',',':'))}" for k,v in facts.items())
            if rule_result["matched_rules"]:
                explanation=f"{decision} by {rule_result['matched_rules'][-1]} ({reason_codes[-1]}); facts: {fact_text}."
            else:
                explanation=f"{decision} by default ({reason_codes[-1]}); facts: {fact_text}."
            body={"decision":decision,"reason_codes":reason_codes,"matched_rules":rule_result["matched_rules"],"actions":actions,"balance_after":self.balances[account],"facts":facts,"explanation":explanation}
        self.history[event["seq"]]=event
        if typ=="TRANSFER" and event.get("rail")=="INTERNAL" and body["decision"]=="APPROVE":
            self.balances[event["counterparty"]["account_id"]]+=amount
        return 200,body

    def _verdict(self,event):
        referenced=self.history.get(event["ref_seq"])
        if event["verdict"]=="FRAUD" and referenced and referenced.get("type")=="TRANSFER":
            self.confirmed_fraud.add(referenced["counterparty"]["account_id"])
        hold=self.holds.get(event["ref_seq"])
        if not hold or not hold["open"]: return
        if event["verdict"]=="FRAUD":
            self.balances[hold["account_id"]]+=hold["amount"]
        else:
            if hold["event"]["type"]=="TRANSFER" and hold["event"].get("rail")=="INTERNAL":
                cp=hold["event"]["counterparty"]["account_id"]; self.balances[cp]+=hold["amount"]
        hold["open"]=False

def ack(): return {"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}
def base_response(decision,reason,explanation): return {"decision":decision,"reason_codes":[reason],"matched_rules":[],"actions":[],"explanation":explanation}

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

