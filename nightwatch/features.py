from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .validation import OUT_TYPES, _dt, _path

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

add("agents_90m", ("MFS_CASHOUT",), "account_id", 90, "distinct:agent_id", True)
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
        # Values of different types differ (1, True and "1" are three values).
        vals = {(type(v).__name__, v) for v in (_event_key(e, agg.split(":",1)[1]) for e in rows) if v is not None}
        return len(vals)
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
