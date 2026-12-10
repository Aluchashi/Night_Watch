from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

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
            # null means missing, except first_seen where null is the documented "never paid".
            if value is None and name!="first_seen": return "MISSING_FIELD"
            if not isinstance(value,expected): return "INVALID_FIELD"
            if name=="first_seen" and value is not None:
                if not re.fullmatch(r"\d{4}-\d\d-\d\d",value): return "INVALID_FIELD"
                try: date.fromisoformat(value)
                except ValueError: return "INVALID_FIELD"
    if typ in MONEY:
        if not isinstance(event["account_id"], str): return "INVALID_FIELD"
        if type(event["amount"]) is not int or event["amount"] <= 0: return "INVALID_FIELD"
    if typ == "TRANSFER" and event.get("rail") not in {"NPSB", "BEFTN", "RTGS", "INTERNAL"}: return "INVALID_FIELD"
    if typ == "CARD_TXN" and event.get("entry_mode") not in {"ONLINE", "POS"}: return "INVALID_FIELD"
    if typ == "LOGIN" and type(event.get("success")) is not bool: return "INVALID_FIELD"
    if typ == "ANALYST_VERDICT" and (type(event["ref_seq"]) is not int or event["ref_seq"] < 1 or event["verdict"] not in {"FRAUD", "LEGIT"}): return "INVALID_FIELD"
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
    return None
