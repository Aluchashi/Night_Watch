from __future__ import annotations

import unicodedata
from datetime import date
from typing import Any

from .features import feature_value
from .parser import UNDEFINED, compile_text
from .validation import MONEY_OUT, _dt, _path

KEYWORD_PREFIXES = ("event.", "f.", "account.", "txn.", "counterparty.")


def _get_fact(key: str, event: dict, session: "Night") -> Any:
    if key == UNDEFINED or not key.startswith(KEYWORD_PREFIXES):
        return None
    if key.startswith("event."):
        return _path(event, key[6:])
    if key.startswith("f."):
        return feature_value(key[2:], event, list(session.history.values()) + [event])
    money_out = event.get("type") in MONEY_OUT
    if key == "account.balance":
        return session.balances.get(event.get("account_id")) if money_out else None
    if key == "txn.hour":
        return _dt(event["ts"]).hour if money_out else None
    if key == "txn.geo_is_home":
        geo = event.get("geo")
        return geo == _path(event, "customer.home_geo") if money_out and geo is not None else None
    if key == "txn.amount_pct_of_monthly_avg":
        avg = _path(event, "customer.avg_monthly_out")
        return (event["amount"] * 100) // max(1, avg) if money_out and type(avg) is int else None
    if event.get("type") != "TRANSFER":
        return None
    cp = event.get("counterparty") or {}
    if key == "counterparty.is_new":
        return cp.get("first_seen") is None
    if key == "counterparty.first_seen_days":
        fs = cp.get("first_seen")
        if not fs:
            return None
        return (_dt(event["ts"]).date() - date.fromisoformat(fs)).days
    if key == "counterparty.confirmed_fraud":
        return cp.get("account_id") in session.confirmed_fraud
    if key == "counterparty.mins_since_beneficiary_add":
        acct = cp.get("account_id")
        prev = [e for e in session.history.values()
                if e.get("type") == "BENEFICIARY_ADD" and e["customer"]["id"] == event["customer"]["id"]
                and e["beneficiary"]["account_id"] == acct]
        if not prev:
            return None
        latest = max(prev, key=lambda x: x["seq"])
        return int((_dt(event["ts"]) - _dt(latest["ts"])).total_seconds() // 60)
    return None


def compile_rules(ruleset: dict) -> list[dict]:
    compiled = []
    for r in sorted(ruleset["rules"], key=lambda x: (x["priority"], x["id"])):
        if r["enabled"]:
            compiled.append(compile_text(r["text"], r))
    return compiled


def _same(a: Any, b: Any) -> bool:
    return type(a) is type(b) and a == b


def _leaf(cond: dict, event: dict, night: "Night", cache: dict) -> bool:
    if "all" in cond:
        return all(_leaf(x, event, night, cache) for x in cond["all"])
    if "any" in cond:
        return any(_leaf(x, event, night, cache) for x in cond["any"])
    if "not" in cond:
        return not _leaf(cond["not"], event, night, cache)
    key = cond["fact"]
    if key not in cache:
        try:
            cache[key] = _get_fact(key, event, night)
        except Exception:
            cache[key] = None
    value = cache[key]
    op = cond["op"]
    if op == "is_missing":
        return value is None
    target = cond.get("value")
    if value is None:
        return False
    if op in ("eq", "neq"):
        if target is None or isinstance(target, (list, dict)) or type(value) is not type(target):
            return False
        return (value == target) if op == "eq" else (value != target)
    if op in ("in", "not_in"):
        if not isinstance(target, list):
            return False
        hit = any(_same(value, v) for v in target)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(value, str) or not isinstance(target, list):
            return False
        hay = unicodedata.normalize("NFC", value).lower()
        return any(isinstance(v, str) and unicodedata.normalize("NFC", v).lower() in hay for v in target)
    if type(value) is not int or type(target) is not int:
        return False
    return {"gt": value > target, "gte": value >= target, "lt": value < target, "lte": value <= target}.get(op, False)


def evaluate(event: dict, night: "Night") -> tuple[dict, dict]:
    """Run the live ruleset; returns the rule result and the fact cache it filled."""
    matched: list[str] = []
    reasons: list[str] = []
    decision = night.default.get("decision", "APPROVE")
    reason = night.default.get("reason", "NONE")
    freeze_any = False
    cache: dict = {}
    for rule in night.rules:
        if _leaf(rule["when"], event, night, cache):
            matched.append(rule["id"])
            decision = rule["then"]["decision"]
            reasons.append(rule["then"]["reason"])
            freeze_any = freeze_any or (decision == "DECLINE" and rule["then"].get("freeze", False))
            if rule["stop"]:
                break
    return {"decision": decision, "reason_codes": reasons or [reason], "matched_rules": matched, "freeze": freeze_any}, cache


def all_used_facts(rules: list[dict]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()

    def walk(c: dict) -> None:
        if "fact" in c and c["fact"] not in seen:
            seen.add(c["fact"])
            result.append(c["fact"])
        for k in ("all", "any"):
            for x in c.get(k, []):
                walk(x)
        if "not" in c:
            walk(c["not"])
    for r in rules:
        walk(r["when"])
    return result


def reported_facts(rules: list[dict], event: dict, night: "Night", cache: dict) -> dict:
    """Every keyword fact (not event.*) the enabled rules read, computed before money moves."""
    out = {}
    for k in all_used_facts(rules):
        if k.startswith("event.") or k == UNDEFINED or not k.startswith(KEYWORD_PREFIXES):
            continue
        if k not in cache:
            try:
                cache[k] = _get_fact(k, event, night)
            except Exception:
                cache[k] = None
        out[k] = cache[k]
    return out
