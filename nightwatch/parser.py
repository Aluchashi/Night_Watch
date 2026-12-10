"""Translate the desk's spoken English rule texts into the compiled rule language.

The desk follows fixed conventions (Rule Language §1.7): every value is in digits or in
double quotes, boundaries use a fixed vocabulary, grouping is always explicit, and the
outcome uses fixed words. The translator works in four passes:

1. pull the outcome (decision, reason, freeze, stop) out of the text;
2. protect everything that must not be split (quoted values, value lists, boundary
   phrases, parentheses, lists of event kinds) by replacing it with a token;
3. split the remaining condition into an all/any/not tree;
4. turn each leaf into {fact, op, value} by recognising which keyword it describes.

A leaf that describes nothing in the keyword table reads an undefined (always missing)
fact, as Rule Language §1.6 item 5 requires.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

from .features import FEATURES

UNDEFINED = "undefined"
OUT = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
BOOLEAN_FACTS = {"txn.geo_is_home", "counterparty.is_new", "counterparty.confirmed_fraud", "event.success"}

KIND_PATTERNS: list[tuple[str, str]] = [
    ("SIM_SWAP", r"sim[ -]?swaps?|sim (?:card )?(?:was |were |got |has been |had been )?(?:last |most recently )?(?:swapped|replaced)|swapped (?:the |their |his |her )?sim"),
    ("DEVICE_CHANGE", r"device changes?|(?:last |most recently )?changed (?:the |their |his |her )?device|moved (?:the account )?(?:on)?to a new device|switched devices?"),
    ("PASSWORD_RESET", r"password resets?|password (?:was |were |got |has been |had been )?(?:last |most recently )?reset|reset (?:the |their |his |her )?password"),
    ("BENEFICIARY_ADD", r"beneficiary adds?|beneficiar(?:y|ies)"),
    ("MFS_CASHOUT", r"mfs cash-?outs?|cash-?outs?"),
    ("CARD_TXN", r"card payments?|card transactions?"),
    ("BILL_PAY", r"bill payments?"),
    ("SALARY_CREDIT", r"salary credits?"),
    ("REMITTANCE_IN", r"incoming remittances?|remittances?"),
    ("TRANSFER", r"transfers?"),
    ("LOGIN", r"log-?ins?|log(?:ged)? in|login attempts?|sign-?ins?"),
]
_KIND_ALT = "|".join(f"(?:{p})" for _, p in KIND_PATTERNS)
_KIND_ITEM = rf"(?:(?:an?|the|made|making|did|sent|sending)\s+)?(?:(?:an?|the)\s+)?(?:{_KIND_ALT})"
_KIND_LIST = re.compile(rf"\b{_KIND_ITEM}(?:\s*,\s*(?:(?:or|and)\s+)?{_KIND_ITEM})*\s*,?\s+(?:or|and)\s+{_KIND_ITEM}\b")

ENUMS: dict[str, dict[str, str]] = {
    "event.rail": {"npsb": "NPSB", "beftn": "BEFTN", "rtgs": "RTGS", "internal": "INTERNAL"},
    "event.customer.segment": {"expat famil(?:y|ies)": "EXPAT_FAMILY", "expat_family": "EXPAT_FAMILY", "elderly": "ELDERLY",
                               "students?": "STUDENT", "salaried": "SALARIED", "business(?:es)?": "BUSINESS", "general": "GENERAL"},
    "event.entry_mode": {"online": "ONLINE", "point of sale": "POS", "pos": "POS", "in[- ]person": "POS", "in[- ]store": "POS"},
    "event.verdict": {"fraud": "FRAUD", "legit(?:imate)?": "LEGIT"},
    "event.customer.age_band": {"§e60§": "60+"},
    "event.type": {f"(?:{p})": k for k, p in KIND_PATTERNS},
}
_ENUM_ITEM = "|".join(sorted({k for m in ENUMS.values() for k in m}, key=len, reverse=True))
_ENUM_LOOKUP = [(k, v) for m in ENUMS.values() for k, v in m.items()]

REASONS = [("account takeover", "ACCOUNT_TAKEOVER"), ("mule activity", "MULE_ACTIVITY"),
           ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"), ("card testing", "CARD_TESTING"),
           ("dormant reactivation", "DORMANT_REACTIVATION")]


class _Ctx:
    def __init__(self) -> None:
        self.quotes: list[str] = []
        self.lists: list[list[Any]] = []
        self.parens: list[str] = []
        self.kinds: list[str] = []

    def expand(self, s: str) -> str:
        """Put parentheses and kind lists back, for recognising what a leaf talks about."""
        s = re.sub(r"§p(\d+)§", lambda m: " (" + self.parens[int(m.group(1))] + ") ", s)
        return re.sub(r"§k(\d+)§", lambda m: self.kinds[int(m.group(1))], s)


# ---------------------------------------------------------------- outcome

def _outcome(low: str) -> tuple[str, str, bool, bool]:
    words = re.findall(r"\b(approv|hold|declin)\w*", low)
    if not words:
        raise ValueError("no decision in rule text")
    decision = {"approv": "APPROVE", "hold": "HOLD", "declin": "DECLINE"}[words[0]]
    reason = "NONE"
    for phrase, code in REASONS:
        if phrase in low:
            reason = code
            break
    freeze = decision == "DECLINE" and bool(re.search(r"\bfr(?:ee|o)z\w*", low))
    if re.search(r"\bkeep(?:s|ing)? check\w*|\bcontinu\w* check\w*|\bcheck\w* the rest\b", low):
        stop = False
    else:
        stop = bool(re.search(r"\b(?:further|more|other|remaining) rules\b", low))
    return decision, reason, freeze, stop


_OUTCOME_RES = [
    r"\b(?:you\s+should\s+|we\s+should\s+|should\s+|we\s+)?(?:approv|hold|declin)\w*\s+(?:it|this|the (?:event|payment|transaction|transfer))\b(?:\s*\(?\s*for (?:the )?analysts?(?: to review)?\s*\)?)?",
    r"\b(?:it\s+(?:should|must|will)\s+be|it\s+is|it's)\s+(?:approved|held|declined)\b(?:\s+for (?:the )?analysts?)?",
    r"\bput it on hold\b(?:\s+for (?:the )?analysts?)?",
    r"\bas (?:an? )?(?:account takeover|mule activity|social engineering scam|card testing|dormant reactivation)\b",
    r"\bwith no fraud reason\b",
    r"\bfr(?:ee|o)z\w*\s+(?:the|their|this|that)\s+account\b",
    r"\bthe account (?:is |gets |should be )?frozen\b",
    r"\b(?:don't|do not|doesn't|does not|never|no need to)\s+check\w* any (?:further|more|other) rules\b",
    r"\bno (?:further|more|other) rules (?:are|get|should be)? ?checked\b",
    r"\bkeep(?:s|ing)? check\w* the rest\b",
    r"\b(?:once|when|if) (?:that|this|it|the rule) (?:matches|is matched|applies)\b",
    r"\bin that case\b",
]


def _condition_text(text: str) -> str:
    s = text
    for r in _OUTCOME_RES:
        s = re.sub(r, " §o§ ", s)
    # Connectors around removed outcome parts.
    s = re.sub(r"(?:[\s,;]*(?:\band\b|\bthen\b|\balso\b)?[\s,;]*§o§)+", " §o§ ", s)
    s = re.sub(r"§o§(?:[\s,;]*(?:\band\b|\bthen\b)\s*(?=§o§))+", "§o§", s)
    sentences = re.split(r"(?<=[.!?])\s+", s)
    keep = []
    for sent in sentences:
        body = re.sub(r"§o§", " ", sent)
        body = re.sub(r"\b(?:and|then|also|so)\b", " ", body)
        if re.search(r"[a-z0-9§]", body):
            keep.append(sent)
    s = " ".join(keep)
    s = re.sub(r"\s*§o§\s*", " , ", s)
    s = re.sub(r"^[\s,;.:]*(?:(?:if|when|whenever|where|provided that|in case)\b[\s,]*)?", "", s)
    s = re.sub(r"[\s,;.:]*(?:\bthen\b)?[\s,;.:]*$", "", s)
    s = re.sub(r"\s+", " ", s).strip(" ,;.")
    s = re.sub(r"^(?:if|when|whenever)\s+", "", s)
    return s


# ---------------------------------------------------------------- protection

def _value_token(raw: str) -> Any:
    raw = raw.strip()
    m = re.fullmatch(r"(?:the string\s+)?§q(\d+)§", raw)
    if m:
        return ("Q", int(m.group(1)))
    m = re.fullmatch(r"(?:the number\s+)?(-?\d+)", raw)
    if m:
        return int(m.group(1))
    if raw in ("true", "false"):
        return raw == "true"
    if raw == "null":
        return None
    for k, v in _ENUM_LOOKUP:
        if re.fullmatch(k, raw):
            return v
    return raw


def _protect(cond: str, ctx: _Ctx) -> str:
    s = cond
    # Age bands are strings, so their digits must never become numbers.
    s = re.sub(r"\b(aged?|age band(?: is)?|age group(?: is)?)\s+60\s*(?:\+|or (?:more|older|over|above))",
               r"\1 §e60§", s)
    s = re.sub(r"\b60\s*\+", "§e60§", s)
    # Fixed phrases whose "or" is not a grouping word.
    s = re.sub(r"\bcity or district\b", "city-district", s)
    s = re.sub(r"\bsucceeded or failed\b|\bfailed or succeeded\b", "succeeded-failed", s)

    def band(m: re.Match) -> str:
        ctx.quotes.append(m.group(0))
        return f"§q{len(ctx.quotes) - 1}§"
    s = re.sub(r"(?<![\d§])(18-25|26-35|36-45|46-59)(?![\d§])", band, s)

    # Empty lists and empty groups, said the way the desk says them.
    s = re.sub(r"\ball of an empty (?:list|group|set) of conditions(?: (?:are|is) (?:met|true))?(?:\s*,\s*which is always true)?",
               " §true§ ", s)
    s = re.sub(r"\b(?:any(?: one)?|at least one|either) of an empty (?:list|group|set) of conditions(?: (?:is|are) (?:met|true))?(?:\s*,\s*which is never true)?",
               " §false§ ", s)

    def empty(m: re.Match) -> str:
        ctx.lists.append([])
        verb = "contains any of" if m.group(1).startswith("contains") else ("none of" if m.group(1) == "none of" else "one of")
        return f"{verb} §l{len(ctx.lists) - 1}§"
    s = re.sub(r"\b(contains any of|none of|one of|any of)(?:\s+these)?(?:\s*,?\s*ignoring case)?\s*:?\s*(?:one of\s+)?an empty (?:list|set)(?: of (?:values|strings|elements))?(?:\s*,?\s*ignoring case)?(?:\s*,\s*which is (?:never|always) true)?",
               empty, s)

    item = rf"(?:the number\s+-?\d+|the string\s+§q\d+§|§q\d+§|-?\d+|true|false|null|{_ENUM_ITEM})"
    end = r"(?![\w+-])"
    list_re = re.compile(rf"\b(contains any of|none of|one of|any of)(?:\s+(?:these|the following|these values|the values|these strings|the strings))?(?:\s*,?\s*ignoring case)?\s*:?\s*({item}{end}(?:\s*,\s*(?:(?:and|or)\s+)?{item}{end}|\s+(?:and|or)\s+{item}{end})*)")

    def values(m: re.Match) -> str:
        items = [_value_token(x) for x in re.findall(item, m.group(2))]
        ctx.lists.append(items)
        verb = "contains any of" if m.group(1).startswith("contains") else ("none of" if m.group(1) == "none of" else "one of")
        return f"{verb} §l{len(ctx.lists) - 1}§"
    s = list_re.sub(values, s)

    s = re.sub(r"\b(?:is|are|was|were)?\s*(?:missing or (?:is )?null|null or missing)\b", " §missing§ ", s)

    # Boundaries (Rule Language §1.7): the operator token is put in front of its number.
    units = r"((?:\s+(?!or\b|and\b)[a-z%'-]+){0,2})"
    s = re.sub(rf"(?<![\w§])(-?\d+){units}\s+or\s+(?:more|greater|higher|above|over)\b", r"§ge§ \1\2", s)
    s = re.sub(rf"(?<![\w§])(-?\d+){units}\s+or\s+(?:less|fewer|lower|below|under)\b", r"§le§ \1\2", s)
    s = re.sub(r"\bno (?:more|greater|higher) than\b", "§le§", s)
    s = re.sub(r"\b(?:no|not) (?:less|fewer|lower) than\b", "§ge§", s)
    s = re.sub(r"\bat least\b", "§ge§", s)
    s = re.sub(r"\bat most\b", "§le§", s)
    s = re.sub(r"\b(?:more|greater|higher|larger|bigger) than\b", "§gt§", s)
    s = re.sub(r"\b(?:less|fewer|lower|smaller) than\b", "§lt§", s)

    # "..., counting this one, ..." belongs to the feature it follows: keep it out of the comma split.
    inc = r"(?:not )?(?:counting|including|excluding|plus|with|without counting|leaving out|not including) (?:this|the current) (?:one|event|transfer|payment|cash-?out)(?: itself)?(?: too| as well)?"
    s = re.sub(rf",\s*({inc})\s*(?:,|(?=\s+(?:is|was|are|were|equals|§)))", r" (\1) ", s)
    s = re.sub(rf",\s*((?:with |and )?(?:this|the current) (?:one|event) (?:included|counted|not included|excluded|counting too|too))\s*,", r" (\1) ", s)

    def paren(m: re.Match) -> str:
        ctx.parens.append(m.group(1))
        return f" §p{len(ctx.parens) - 1}§ "
    while re.search(r"\([^()]*\)", s):
        s = re.sub(r"\(([^()]*)\)", paren, s)

    def kinds(m: re.Match) -> str:
        ctx.kinds.append(m.group(0))
        return f"§k{len(ctx.kinds) - 1}§"
    s = _KIND_LIST.sub(kinds, s)
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------- structure

_FILLER = re.compile(r"^(?:(?:and|or|but|also|then|plus|that|so|in addition|additionally|as well as|"
                     r"on top of (?:that|this|those|both of those|all of those|all that|both|all of that)|"
                     r"if|when|whenever|where|provided that|in case)\b[\s,]*)+")
_HEADER = re.compile(r"^([^:§]{0,90}?):\s*(.+)$")
_HEADER_WORDS = re.compile(r"^(?:(?:all|any|any one|at least one|each|every one|both|either|one) of (?:these|the following|them)|"
                           r"(?:two|three|four|five|six|seven|eight|nine|ten|\d+) (?:things|conditions)|the following|these|both of|all of)\b")
# A nested group opener after "and"/"or" whose group runs on with commas (a header list): it takes the rest.
_OPENER = re.compile(r"(?:[\s,;]+)(and|or)\s+((?:both|either|it is not the case that|it's not the case that|"
                     r"(?:all|any|any one|at least one) of (?:these|the following)|(?:two|three|four|five|\d+) (?:things|conditions))\b)")


def _clean(s: str) -> str:
    s = s.strip(" ,;.:")
    prev = None
    while prev != s:
        prev = s
        s = _FILLER.sub("", s).strip(" ,;.:")
    return s


def _make(comb: str, items: list[dict]) -> dict:
    flat: list[dict] = []
    for c in items:
        if comb in c and len(c) == 1:
            flat.extend(c[comb])
        else:
            flat.append(c)
    return flat[0] if len(flat) == 1 else {comb: flat}


def _split(s: str) -> list[tuple[str, str | None]]:
    """Split at the top level into (item, connector) pairs; group openers swallow the rest."""
    for m in _OPENER.finditer(s):
        tail = s[m.start(2):]
        if ":" in tail and _HEADER_WORDS.search(_clean(re.sub(r"^(?:both|either|it is not the case that|it's not the case that)\s+", "", tail))) \
                or ":" in tail and re.match(r"^(?:both|either|it is not the case that|it's not the case that)\b", tail):
            return _split(s[:m.start()]) + [(tail, "or" if m.group(1) == "or" else "and")]
    pieces = [p for p in re.split(r"\s*[,;]\s*", s) if p.strip()]
    out: list[tuple[str, str | None]] = []
    i = 0
    while i < len(pieces):
        p = pieces[i].strip()
        m = re.match(r"^(and|or|but)\b\s*(.*)$", p)
        conn = None
        if m:
            conn = "or" if m.group(1) == "or" else "and"
            p = m.group(2)
        p = _clean(p)
        after_not = re.sub(r"^(?:it is|it's) not the case that\s+", "", p)
        if (_HEADER.match(after_not) and _HEADER_WORDS.search(_HEADER.match(after_not).group(1))) or \
           (after_not != p and re.match(r"^(?:both|either)\b", after_not) and ":" in ", ".join(pieces[i:])):
            out.append((", ".join([p] + pieces[i + 1:]), conn))
            break
        if p:
            out.append((p, conn))
        i += 1
    if len(out) != 1:
        return out
    # One piece: split on bare and/or, letting group openers absorb what follows.
    text, conn0 = out[0]
    parts = re.split(r"\s+(and|or)\s+", text)
    if len(parts) == 1:
        return out
    res: list[tuple[str, str | None]] = [(parts[0], conn0)]
    j = 1
    while j < len(parts):
        conn, piece = parts[j], parts[j + 1]
        if re.match(r"^(?:both|either|it is not the case|it's not the case|all of|any one of|any of)\b", _clean(piece)):
            piece = " ".join([piece] + parts[j + 2:])
            res.append((piece, conn))
            break
        res.append((piece, conn))
        j += 2
    if re.match(r"^(?:both|either|it is not the case|it's not the case)\b", _clean(res[0][0])):
        return [(text, conn0)]
    return res


def _parse(s: str, ctx: _Ctx, depth: int = 0) -> dict:
    s = _clean(s)
    if depth > 12:
        return _leaf(s, ctx)
    if re.match(r"^(?:both|either|it is not the case that|it's not the case that)\b", s):
        # "either A or B, and C": the opener covers only its own group, the comma list is the top level.
        items = _split(s)
        if len(items) > 1:
            comb = "any" if any(c == "or" for _, c in items[1:]) else "all"
            return _make(comb, [_parse(x, ctx, depth + 1) for x, _ in items])
    m = re.match(r"^(?:it is|it's) not the case that\s+(.+)$", s)
    if m:
        return {"not": _parse(m.group(1), ctx, depth + 1)}
    m = _HEADER.match(s)
    if m and _HEADER_WORDS.search(m.group(1)):
        comb = "any" if re.search(r"\b(?:any|at least one|either|one of)\b", m.group(1)) else "all"
        return _make(comb, [_parse(x, ctx, depth + 1) for x, _ in _split(m.group(2))] or [{comb: []}])
    m = re.match(r"^(both|either)\b\s*(?:of these|of the following)?\s*:?\s*(.+)$", s)
    if m:
        comb = "all" if m.group(1) == "both" else "any"
        items = _split(m.group(2))
        return _make(comb, [_parse(x, ctx, depth + 1) for x, _ in items])
    items = _split(s)
    if len(items) > 1:
        comb = "any" if any(c == "or" for _, c in items[1:]) else "all"
        return _make(comb, [_parse(x, ctx, depth + 1) for x, _ in items])
    return _leaf(s, ctx)


# ---------------------------------------------------------------- leaves

_INC_NEG = re.compile(r"\b(?:not counting|excluding|without counting|leaving out|not including|except) (?:this|the current)\b|"
                      r"\b(?:this|the current) (?:one|event)\b[^,]{0,20}\b(?:not counted|excluded|does not count|doesn't count|not included)")
_INC_POS = re.compile(r"\b(?:counting|including|includes|include|plus|as well as|along with|together with|and also) (?:this|the current)\b|"
                      r"\b(?:this|the current) (?:one|event)(?: itself)?(?: also)? (?:included|counts|counted|too|as well|is included|is counted)\b")
_WINDOWS = [
    re.compile(r"\b(?:in|during|over|within|across|for)\s+the\s+(?:last\s+|past\s+|previous\s+|preceding\s+|prior\s+)?(\d+)\s+minutes?\b(?:\s+(?:before|leading up to|prior to|up to)\s+(?:this|the current|it)\b(?:\s+(?:one|event|transfer|payment|cash-?out))?)?"),
    re.compile(r"\b(?:the\s+)?(?:last|past|previous|preceding)\s+(\d+)\s+minutes?\b"),
    re.compile(r"(?<!§ )(?<!§)\b(\d+)\s+minutes?\s+(?:before|leading up to|prior to)\s+(?:this|the current|it)\b(?:\s+(?:one|event|transfer|payment|cash-?out))?"),
]


def _kinds(e: str) -> set[str]:
    e = re.sub(r"\b(?:this|the current|that) (?:one|event|transfer|card payment|bill payment|mfs cash-?out|cash-?out|payment|login|transaction)\b", " this one ", e)
    found: set[str] = set()
    if re.search(r"\boutgoing payments?\b|\bpayments? out\b|\bmoney[- ]out\b", e):
        found |= OUT
    for kind, pattern in KIND_PATTERNS:
        if re.search(rf"\b(?:{pattern})\b", e):
            found.add(kind)
    return found


def _feature(e: str) -> tuple[str | None, str]:
    """Return (feature keyword or UNDEFINED, leaf text with feature-only phrases removed), or (None, e)."""
    kinds = _kinds(e)
    since = re.search(r"\bminutes? (?:since|after|ago|have passed|had passed|passed|elapsed)\b|\bhow long (?:ago|since)\b|\bhow many minutes\b|\bminutes have gone by\b|§(?:ge|le|gt|lt)§\s*\d+\s+minutes?\s+(?:before|earlier than|prior to)\s+(?:this|the current|it)\b", e)
    window = None
    rest = e
    for w in _WINDOWS:
        m = w.search(e)
        if m:
            window = int(m.group(1))
            rest = e[:m.start()] + " " + e[m.end():]
            break
    fail = bool(re.search(r"\bfail|\bunsuccessful|\bdid ?n[o']t (?:work|succeed)|\bwrong password", e))
    success = not fail and bool(re.search(r"\bsuccess(?:ful(?:ly)?)?\b|\bsucceeded\b|\bworked\b", e))

    if since and window is None:
        if "BENEFICIARY_ADD" in kinds or re.search(r"\b(?:saved|added)\b.*\bpayee\b", e):
            return "counterparty.mins_since_beneficiary_add", e
        target = {
            "SIM_SWAP": "mins_since_sim_swap", "DEVICE_CHANGE": "mins_since_device_change",
            "PASSWORD_RESET": "mins_since_reset",
        }
        if kinds and kinds <= OUT and (kinds == OUT or re.search(r"\boutgoing\b", e)):
            return "f.mins_since_out", e
        for k, name in target.items():
            if k in kinds:
                return "f." + name, e
        if "LOGIN" in kinds:
            return ("f.mins_since_fail" if fail else "f.mins_since_login" if success else UNDEFINED), e
        if kinds == OUT:
            return "f.mins_since_out", e
        return UNDEFINED, e

    if window is not None:
        agg = "count"
        field = None
        m = re.search(r"\b(?:different|distinct|unique)\s+(?:[a-z'-]+\s+){0,2}?(agents?|devices?|customers?|people|persons|users|accounts?|senders?|payers?)\b", rest)
        if m:
            agg = "distinct"
            noun = m.group(1)
            field = ("agent_id" if noun.startswith("agent") else "device_id" if noun.startswith("device")
                     else "customer.id" if noun[0] in "cpu" and not noun.startswith("payer") else "account_id")
        elif re.search(r"\b(?:largest|biggest|highest|maximum|max|greatest)\b", rest):
            agg = "max"
        elif re.search(r"\b(?:total|sum|combined|added up|add up|altogether)\b", rest):
            agg = "sum"
        filt = None
        if "LOGIN" in kinds and fail:
            filt = "success=false"
        big = re.search(r"(?:§ge§\s*10000(?!\d)|(?<!\d)10000\b[^§]{0,12}§ge§)", rest)
        small = re.search(r"(?:§le§\s*100(?!\d)|(?<!\d)100\b[^§]{0,12}§le§)", rest)
        if big and kinds and kinds <= {"TRANSFER", "MFS_CASHOUT"}:
            filt = "amount>=10000"
            rest = rest[:big.start()] + " " + rest[big.end():]
        elif small and kinds == {"CARD_TXN"}:
            filt = "amount<=100"
            rest = rest[:small.start()] + " " + rest[small.end():]
        elif agg == "sum" and re.search(r"\bnever (?:been )?paid|\bnew payees?\b|\bfirst time\b|\bfirst[- ]seen\b", rest):
            filt = "counterparty.first_seen_missing"
        inc = bool(_INC_POS.search(e)) and not _INC_NEG.search(e)
        candidates = []
        for name, spec in FEATURES.items():
            sagg, _, sfield = spec.agg.partition(":")
            if sagg != agg or spec.window != window or spec.filt != filt or spec.include_current != inc:
                continue
            if agg == "distinct" and sfield != field:
                continue
            if kinds and set(spec.kinds) != kinds:
                continue
            candidates.append(name)
        if len(candidates) > 1:
            key = ("device_id" if re.search(r"\b(?:same|this|that|the) device\b", e)
                   else "card_id" if re.search(r"\b(?:same|this|that|the) card\b", e)
                   else "counterparty.account_id" if re.search(r"\bpayee\b", e)
                   else "account_id" if re.search(r"\b(?:same|this|that|the) account\b", e)
                   else "customer.id")
            candidates = [c for c in candidates if FEATURES[c].key == key] or candidates
        return ("f." + candidates[0] if candidates else UNDEFINED), rest

    last = re.search(r"\b(?:latest|last|most recent|previous|prior|earlier)\b", e)
    if last:
        if re.search(r"\bmemo\b|\bnote\b", e):
            if "MFS_CASHOUT" in kinds:
                return "f.last_out_memo", e
            return "f.last_memo", e
        if re.search(r"\bmethod\b|\bhow .*password\b.*\breset\b|\breset (?:by|via|through|using)\b|\b(?:done|made|carried out) (?:by|via|through|using)\b", e) and "PASSWORD_RESET" in kinds:
            return "f.last_reset_method", e
        if re.search(r"\bnew device\b|\b(?:moved|changed|switched|went)\b.*\bto\b", e) and "DEVICE_CHANGE" in kinds:
            return "f.new_device", e
    if re.search(r"\b(?:number of|how many|total of|sum of|largest|biggest|highest)\b", e) and kinds:
        return UNDEFINED, e
    return None, e


_EVENT_FIELDS: list[tuple[str, str]] = [
    (r"payee'?s? bank|bank of the payee|payee is (?:at|with|banking)", "event.counterparty.bank"),
    (r"payee'?s? name|name of the payee|payee is called|payee named", "event.counterparty.name"),
    (r"first[- ]seen|date (?:on which |when )?.*first paid", "event.counterparty.first_seen"),
    (r"payee'?s? account|payee account|account (?:of the payee|being paid|it goes to)", "event.counterparty.account_id"),
    (r"beneficiary'?s? bank", "event.beneficiary.bank"),
    (r"beneficiary'?s? name", "event.beneficiary.name"),
    (r"beneficiar", "event.beneficiary.account_id"),
    (r"merchant'?s? country|merchant (?:is )?(?:based|located)|country of the merchant|merchant .*country|merchant (?:is )?(?:in|from)\b", "event.merchant.country"),
    (r"merchant'?s? category|merchant category|merchant sells|category of the merchant|kind of merchant|type of merchant|merchant .*category", "event.merchant.category"),
    (r"merchant", "event.merchant.id"),
    (r"biller|kind of bill|type of bill|bill category|category of the bill|bill is for", "event.biller_category"),
    (r"entry mode|\bonline\b|point of sale|\bpos\b|in[- ]person|in[- ]store|how the card was used", "event.entry_mode"),
    (r"remittance.*\b(?:from|country)\b|source country|country .*remittance", "event.source_country"),
    (r"salary|who paid|employer|\bpaid by\b", "event.source"),
    (r"average monthly|monthly average|each month|per month|usual monthly", "event.customer.avg_monthly_out"),
    (r"account (?:was |has been )?opened|account age|age of the account|account is .*old|\bopened\b", "event.customer.account_age_days"),
    (r"last active|\binactive\b|last activity|been active|dormant", "event.customer.last_active_days"),
    (r"(?:usual|home) (?:city|district|place|town|area|location)", "event.customer.home_geo"),
    (r"age band|age group|\baged?\b|years old|§e60§", "event.customer.age_band"),
    (r"segment|elderly|\bstudents?\b|salaried|business|expat|\bgeneral\b", "event.customer.segment"),
    (r"customer'?s? id\b|customer id|customer identifier|the customer is §q", "event.customer.id"),
    (r"\bmemo\b|\bnote\b|\bwrote\b|\bmessage\b", "event.memo"),
    (r"\brail\b|\bsent (?:by|over|via|through|on|using)\b|\bnpsb\b|\bbeftn\b|\brtgs\b|\binternal\b", "event.rail"),
    (r"\bagent\b", "event.agent_id"),
    (r"old device|previous device|device before", "event.old_device_id"),
    (r"new device|device after", "event.new_device_id"),
    (r"\bdevice\b", "event.device_id"),
    (r"\bcard\b", "event.card_id"),
    (r"\bmethod\b|how the password was reset|reset (?:by|via|through|using)", "event.method"),
    (r"\bverdict\b", "event.verdict"),
    (r"referenced? seq|which event", "event.ref_seq"),
    (r"where .*\bmade\b|city-district|location|\bgeo\b|\bplace\b|made (?:in|from)|\bcity\b|\bdistrict\b", "event.geo"),
    (r"\bsuccess|succeeded|\bworked\b", "event.success"),
    (r"\bamount\b|\btaka\b|how much", "event.amount"),
    (r"event type|type of (?:the |this )?event|kind of event|(?:the event|this event|this|it) (?:is|was) an?\b|\bit's an?\b", "event.type"),
    (r"\baccount\b", "event.account_id"),
]


# Attributes the keyword table never defines (Rule Language §1.6 item 5): such a leaf reads a
# missing fact even when it also names something real ("the device's trust level").
_UNDEFINED_WORDS = re.compile(r"\b(?:score|scores|rating|ratings|trust|reputation|risk|probability|confidence|velocity|"
                              r"limit|tier|grade|level|levels|flagged|blacklist(?:ed)?|watchlist(?:ed)?)\b")


def _builtin(e: str) -> str | None:
    if re.search(r"\bpercent|\bpercentage\b|%", e):
        return "txn.amount_pct_of_monthly_avg"
    if re.search(r"\bbalance\b|could still spend|can still spend|available to spend", e):
        return "account.balance"
    if re.search(r"\bhours?\b|\bo'clock\b", e):
        return "txn.hour"
    if re.search(r"\bconfirmed\b|\bfraudster\b", e) and re.search(r"\bpayee\b|\bcounterparty\b|\brecipient\b", e):
        return "counterparty.confirmed_fraud"
    if re.search(r"\bdays?\b", e) and re.search(r"\bfirst (?:paid|sent|payment)\b|\bfirst paid\b", e):
        return "counterparty.first_seen_days"
    if re.search(r"\bnever (?:been )?paid\b|\bnew payee\b|\bpayee (?:is|was) new\b|\bpaid before\b|\bnever sent\b|\bpayee .*\bnew\b|\bnew\b.*\bpayee\b", e):
        return "counterparty.is_new"
    if re.search(r"(?:usual|home) (?:city|district|place|town|area|location)", e) and "§q" not in e:
        return "txn.geo_is_home"
    return None


def _event_field(e: str) -> str | None:
    for pattern, fact in _EVENT_FIELDS:
        if re.search(pattern, e):
            return fact
    return None


def _scalar(text: str, fact: str, ctx: _Ctx) -> tuple[bool, Any]:
    m = re.search(r"the string\s+§q(\d+)§", text)
    if m:
        return True, ctx.quotes[int(m.group(1))]
    m = re.search(r"the number\s+(-?\d+)", text)
    if m:
        return True, int(m.group(1))
    m = re.search(r"§q(\d+)§", text)
    if m:
        return True, ctx.quotes[int(m.group(1))]
    m = re.search(r"\b(true|false|null)\b", text)
    if m:
        return True, {"true": True, "false": False, "null": None}[m.group(1)]
    if fact in ENUMS:
        for k, v in sorted(ENUMS[fact].items(), key=lambda kv: len(kv[0]), reverse=True):
            if re.search(rf"\b{k}\b" if not k.startswith("§") else re.escape(k), text):
                return True, v
    if fact == "event.type":
        for kind, pattern in KIND_PATTERNS:
            if re.search(rf"\b(?:{pattern})\b", text):
                return True, kind
        if re.search(r"\boutgoing payment\b", text):
            return False, None
    nums = re.findall(r"(?<![\w§-])(-?\d+)(?![\w§])", text)
    if nums:
        return True, int(nums[-1])
    return False, None


def _list_value(idx: int, ctx: _Ctx) -> list[Any]:
    out = []
    for v in ctx.lists[idx]:
        out.append(ctx.quotes[v[1]] if isinstance(v, tuple) and v and v[0] == "Q" else v)
    return out


def _event_type_leaf(e: str) -> dict | None:
    """'it's a card payment', 'this is a transfer or an MFS cash-out': a leaf that only names event kinds."""
    m = re.fullmatch(r"\s*(?:it's|it is|this is|this event is|the event is|the event's type is|the event type is|"
                     r"the type of (?:the |this )?event is)\s+(.+?)\s*", e)
    if not m:
        return None
    body = m.group(1)
    found = []
    for kind, pattern in KIND_PATTERNS:
        for km in re.finditer(rf"\b(?:{pattern})\b", body):
            found.append((km.start(), km.end(), kind))
    found.sort()
    leftover = body
    for start, end, _ in sorted(found, reverse=True):
        leftover = leftover[:start] + " " + leftover[end:]
    if not found or re.sub(r"\b(?:an?|the|or|and)\b|[\s,]", "", leftover):
        return None
    kinds = list(dict.fromkeys(k for _, _, k in found))
    if len(kinds) == 1:
        return {"fact": "event.type", "op": "eq", "value": kinds[0]}
    return {"fact": "event.type", "op": "in", "value": kinds}


def _leaf(raw: str, ctx: _Ctx) -> dict:
    s = _clean(raw)
    if "§true§" in s and len(s) <= 8:
        return {"all": []}
    if "§false§" in s and len(s) <= 9:
        return {"any": []}
    e = ctx.expand(s)
    typed = _event_type_leaf(e)
    if typed:
        return typed
    fact, rest = _feature(e)
    if fact is None:
        fact = UNDEFINED if _UNDEFINED_WORDS.search(re.sub(r"§q\d+§", " ", e)) else (_builtin(e) or _event_field(e) or UNDEFINED)
        rest = e
    if "§missing§" in rest:
        return {"fact": fact, "op": "is_missing", "value": None}
    m = re.search(r"\bcontains any of §l(\d+)§", rest)
    if m:
        return {"fact": fact, "op": "contains_any", "value": _list_value(int(m.group(1)), ctx)}
    m = re.search(r"\bnone of §l(\d+)§|\bnot (?:one|any) of §l(\d+)§", rest)
    if m:
        return {"fact": fact, "op": "not_in", "value": _list_value(int(m.group(1) or m.group(2)), ctx)}
    m = re.search(r"\bone of §l(\d+)§", rest)
    if m:
        return {"fact": fact, "op": "in", "value": _list_value(int(m.group(1)), ctx)}
    comps = list(re.finditer(r"§(ge|le|gt|lt)§\s*(?:the number\s+)?(-?\d+)", rest))
    if comps:
        m = comps[-1]
        return {"fact": fact, "op": {"ge": "gte", "le": "lte", "gt": "gt", "lt": "lt"}[m.group(1)], "value": int(m.group(2))}
    neg = re.search(r"\bis not equal to\b|\bis something other than\b|\bis different from\b|\bdoes not equal\b|\bdoesn't equal\b|\bis not the same as\b|\bis anything other than\b", rest)
    if neg:
        found, value = _scalar(rest[neg.end():], fact, ctx)
        if not found:
            found, value = _scalar(rest, fact, ctx)
        return {"fact": fact, "op": "neq", "value": value}
    m = re.search(r"\b(?:is equal to|equals|equal to|is|was|are|were)\b", rest)
    found, value = _scalar(rest[m.end():], fact, ctx) if m else (False, None)
    if not found:
        found, value = _scalar(rest, fact, ctx)
    if not found and fact in BOOLEAN_FACTS:
        value = not re.search(r"\b(?:outside|away from|not|isn't|wasn't|other than|elsewhere)\b", rest)
    return {"fact": fact, "op": "eq", "value": value}


# ---------------------------------------------------------------- entry point

def compile_text(text: str, rule: dict) -> dict:
    if not isinstance(text, str):
        raise ValueError("rule text is not a string")
    ctx = _Ctx()
    t = unicodedata.normalize("NFC", text).replace("“", '"').replace("”", '"').replace("’", "'")

    def quote(m: re.Match) -> str:
        ctx.quotes.append(m.group(1))
        return f"§q{len(ctx.quotes) - 1}§"
    t = re.sub(r'"([^"]*)"', quote, t)
    low = t.lower()
    decision, reason, freeze, stop = _outcome(low)
    cond = _protect(_condition_text(low), ctx)
    when = _parse(cond, ctx) if cond else {"all": []}
    return {"id": rule["id"], "priority": rule["priority"], "when": when,
            "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}
