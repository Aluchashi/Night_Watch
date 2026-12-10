from __future__ import annotations

import json
import re
import unicodedata
from typing import Any

from .features import FEATURES, feature_value
from .validation import MONEY_OUT, _dt, _path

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
