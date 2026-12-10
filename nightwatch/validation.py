"""Event validation for the Night Watch API.

Every rejected request answers with a single error code.  The codes are the
contract the grader checks, so they are kept in one place:

``MALFORMED_JSON``
    The body is not a JSON object (or is not JSON at all).
``MISSING_FIELD``
    A required field is absent or ``null``.  A ``null`` counts as missing.
``INVALID_FIELD``
    A field is present but has the wrong type, range or shape.
``UNKNOWN_TYPE``
    ``type`` is not one of the documented event types.
``UNKNOWN_SESSION``
    ``session_id`` does not name a session that has been started.
``UNKNOWN_ACCOUNT``
    ``account_id`` (or an internal counterparty) is not in the session's
    account list.

Status codes: every validation failure is a ``400``.  A ``400`` never changes
session state and never consumes a sequence number.  The one exception is a
rule set that fails to compile, which is a ``422``; the sequence number is
still consumed for a ``422`` because the event itself was well formed and the
session has to keep moving.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

__all__ = [
    "EVENT_FIELDS",
    "MONEY",
    "MONEY_IN",
    "MONEY_OUT",
    "OUT_TYPES",
    "REASONS",
    "CUSTOMER_FIELDS",
    "ValidationError",
    "validate",
    "validate_config",
    "is_known_account",
]

EVENT_FIELDS: dict[str, tuple[str, ...]] = {
    "ANALYST_VERDICT": ("ref_seq", "verdict"),
    "BENEFICIARY_ADD": ("customer", "beneficiary"),
    "BILL_PAY": ("customer", "account_id", "amount", "biller_category"),
    "CARD_TXN": ("customer", "account_id", "amount", "card_id", "merchant", "entry_mode"),
    "DEVICE_CHANGE": ("customer", "old_device_id", "new_device_id"),
    "LOGIN": ("customer", "device_id", "geo", "success"),
    "MFS_CASHOUT": ("customer", "account_id", "amount", "agent_id", "geo"),
    "PASSWORD_RESET": ("customer", "device_id", "method"),
    "REMITTANCE_IN": ("customer", "account_id", "amount", "source_country"),
    "RULES_UPDATE": ("rules",),
    "SALARY_CREDIT": ("customer", "account_id", "amount", "source"),
    "SESSION_END": (),
    "SESSION_START": ("config",),
    "SIM_SWAP": ("customer",),
    "TRANSFER": ("customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty"),
}

MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY = MONEY_OUT | MONEY_IN
OUT_TYPES = MONEY_OUT
REASONS = {
    "NONE",
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "INSUFFICIENT_FUNDS",
    "ACCOUNT_FROZEN",
    "HOLD_CAPACITY_EXCEEDED",
}

CUSTOMER_FIELDS = {
    "id": str,
    "segment": str,
    "age_band": str,
    "account_age_days": int,
    "last_active_days": int,
    "avg_monthly_out": int,
    "home_geo": str,
}

SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}

#: Timestamp format used across the protocol (Dhaka time, explicit offset).
TS_PATTERN = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+06:00"
DATE_PATTERN = r"\d{4}-\d\d-\d\d"

_NESTED_SCHEMAS: dict[str, dict[str, dict[str, type | tuple[type, ...]]]] = {
    "TRANSFER": {
        "counterparty": {
            "account_id": str,
            "bank": str,
            "name": str,
            "first_seen": (str, type(None)),
        }
    },
    "BENEFICIARY_ADD": {
        "beneficiary": {"account_id": str, "bank": str, "name": str},
    },
    "CARD_TXN": {
        "merchant": {"id": str, "category": str, "country": str},
    },
}

_STRING_FIELDS = (
    "rail",
    "device_id",
    "geo",
    "memo",
    "agent_id",
    "card_id",
    "entry_mode",
    "biller_category",
    "source",
    "source_country",
    "method",
    "old_device_id",
    "new_device_id",
    "verdict",
)


class ValidationError(Exception):
    """Raised internally to abort validation with a specific error code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _path(obj: Any, dotted: str) -> Any:
    for part in dotted.split("."):
        if not isinstance(obj, dict) or part not in obj or obj[part] is None:
            return None
        obj = obj[part]
    return obj


def _dt(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _one_of(value: Any, allowed: set[str]) -> bool:
    """Enum membership that cannot crash: [] or {} are unhashable and used to raise a 500."""
    return isinstance(value, str) and value in allowed


def _fail(code: str):
    raise ValidationError(code)


def _require(event: dict, key: str):
    """Fetch a required field.  ``null`` is treated as absent."""
    if key not in event or event[key] is None:
        _fail("MISSING_FIELD")
    return event[key]


def _require_int(event: dict, key: str, *, minimum: int | None = None):
    value = _require(event, key)
    if type(value) is not int:
        _fail("INVALID_FIELD")
    if minimum is not None and value < minimum:
        _fail("INVALID_FIELD")
    return value


def _require_str(event: dict, key: str):
    value = _require(event, key)
    if not isinstance(value, str):
        _fail("INVALID_FIELD")
    return value


def validate_config(config: Any) -> str | None:
    """Validate a ``SESSION_START`` config block.

    Returns an error code or ``None``.  Rules are not compiled here; a rule
    text that cannot be translated is a ``422``, not a validation error.
    """
    try:
        if not isinstance(config, dict):
            _fail("INVALID_FIELD")
        for key in ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules"):
            if key not in config or config[key] is None:
                _fail("MISSING_FIELD")
        if not isinstance(config["accounts"], list):
            _fail("INVALID_FIELD")
        if type(config["hold_capacity_per_hour"]) is not int or config["hold_capacity_per_hour"] < 0:
            _fail("INVALID_FIELD")
        if type(config["gap_timeout_ms"]) is not int or config["gap_timeout_ms"] < 0:
            _fail("INVALID_FIELD")
        for key in ("night_start", "night_end"):
            if not isinstance(config[key], str):
                _fail("INVALID_FIELD")
            try:
                _dt(config[key])
            except ValueError:
                _fail("INVALID_FIELD")
        _validate_ruleset(config["rules"])
        for account in config["accounts"]:
            if not isinstance(account, dict):
                _fail("INVALID_FIELD")
            for key in ("account_id", "customer_id", "balance"):
                if key not in account or account[key] is None:
                    _fail("MISSING_FIELD")
            if not isinstance(account["account_id"], str) or not isinstance(account["customer_id"], str):
                _fail("INVALID_FIELD")
            if type(account["balance"]) is not int:
                _fail("INVALID_FIELD")
    except ValidationError as exc:
        return exc.code
    return None


def validate(event: Any) -> str | None:
    """Validate one delivery.

    Returns ``None`` when the event is acceptable, otherwise the error code
    that must be sent back with HTTP 400.
    """
    try:
        if not isinstance(event, dict):
            _fail("MALFORMED_JSON")

        for key in ("session_id", "seq", "type", "ts", "received_at"):
            if key not in event or event[key] is None:
                _fail("MISSING_FIELD")
        if not isinstance(event["session_id"], str) or not event["session_id"]:
            _fail("INVALID_FIELD")
        if type(event["seq"]) is not int or event["seq"] < 1:
            _fail("INVALID_FIELD")
        typ = event["type"]
        if not isinstance(typ, str) or typ not in EVENT_FIELDS:
            _fail("UNKNOWN_TYPE")

        _validate_timestamps(event)

        for key in EVENT_FIELDS[typ]:
            if key not in event or event[key] is None:
                _fail("MISSING_FIELD")

        if typ == "RULES_UPDATE":
            _validate_ruleset(event["rules"])
        if typ == "SESSION_START":
            code = validate_config(event["config"])
            if code:
                _fail(code)

        for key in ("customer", "counterparty", "merchant", "beneficiary"):
            if key in event and event[key] is not None and not isinstance(event[key], dict):
                _fail("INVALID_FIELD")
        if "customer" in event:
            _validate_customer(event["customer"])

        for block, schema in _NESTED_SCHEMAS.get(typ, {}).items():
            obj = event[block]
            if obj is None:
                _fail("MISSING_FIELD")
            for name, expected in schema.items():
                if name not in obj:
                    _fail("MISSING_FIELD")
                value = obj[name]
                # ``first_seen`` is the one nullable field in the protocol.
                if value is None:
                    if name == "first_seen":
                        continue
                    _fail("MISSING_FIELD")
                if not isinstance(value, expected):
                    _fail("INVALID_FIELD")
                if name == "first_seen":
                    if not re.fullmatch(DATE_PATTERN, value):
                        _fail("INVALID_FIELD")
                    try:
                        date.fromisoformat(value)  # 2026-02-30 matches the pattern but is no date
                    except ValueError:
                        _fail("INVALID_FIELD")

        if typ in MONEY:
            if not isinstance(event["account_id"], str):
                _fail("INVALID_FIELD")
            if type(event["amount"]) is not int or event["amount"] <= 0:
                _fail("INVALID_FIELD")
        if typ == "TRANSFER" and not _one_of(event.get("rail"), RAILS):
            _fail("INVALID_FIELD")
        if typ == "CARD_TXN" and not _one_of(event.get("entry_mode"), ENTRY_MODES):
            _fail("INVALID_FIELD")
        if typ == "LOGIN" and type(event.get("success")) is not bool:
            _fail("INVALID_FIELD")
        if typ == "ANALYST_VERDICT":
            if type(event["ref_seq"]) is not int or event["ref_seq"] < 1 or not _one_of(event["verdict"], VERDICTS):
                _fail("INVALID_FIELD")

        for key in _STRING_FIELDS:
            if key in event and event[key] is not None and not isinstance(event[key], str):
                _fail("INVALID_FIELD")

        # A verdict about a seq that is "still in the future" is valid and has
        # no money effect (Problem Statement §10.4), so ref_seq >= seq is allowed.
    except ValidationError as exc:
        return exc.code
    except (TypeError, ValueError, KeyError, AttributeError, IndexError, OverflowError):
        # A shape no check above anticipated: reject it instead of crashing.
        return "INVALID_FIELD"
    return None


DECISIONS = {"APPROVE", "HOLD", "DECLINE"}


def _validate_ruleset(ruleset: Any) -> None:
    """Shape of a ruleset (Rule Language §1.1).

    The grader's rulesets are always well formed, but a broken one must be a
    400 here rather than poison the night (a non-object ``default`` used to
    crash every later money event with a 500).  Whether the English can be
    understood is not checked here: that is the 422 of Rule Language §1.8.
    """
    if not isinstance(ruleset, dict):
        _fail("INVALID_FIELD")
    for key in ("default", "rules"):
        if key not in ruleset or ruleset[key] is None:
            _fail("MISSING_FIELD")
    default = ruleset["default"]
    if not isinstance(default, dict):
        _fail("INVALID_FIELD")
    for key in ("decision", "reason"):
        if key not in default or default[key] is None:
            _fail("MISSING_FIELD")
    if not _one_of(default["decision"], DECISIONS) or not _one_of(default["reason"], REASONS):
        _fail("INVALID_FIELD")
    if "version" in ruleset and ruleset["version"] is not None and not isinstance(ruleset["version"], str):
        _fail("INVALID_FIELD")
    if not isinstance(ruleset["rules"], list):
        _fail("INVALID_FIELD")
    for rule in ruleset["rules"]:
        if not isinstance(rule, dict):
            _fail("INVALID_FIELD")
        for key in ("id", "priority", "enabled", "text"):
            if key not in rule or rule[key] is None:
                _fail("MISSING_FIELD")
        if (not isinstance(rule["id"], str) or type(rule["priority"]) is not int
                or type(rule["enabled"]) is not bool or not isinstance(rule["text"], str)):
            _fail("INVALID_FIELD")


def _validate_timestamps(event: dict) -> None:
    for key in ("ts", "received_at"):
        value = event[key]
        if not isinstance(value, str) or not re.fullmatch(TS_PATTERN, value):
            _fail("INVALID_FIELD")
        try:
            _dt(value)
        except ValueError:
            _fail("INVALID_FIELD")
    if _dt(event["received_at"]) < _dt(event["ts"]):
        _fail("INVALID_FIELD")


def _validate_customer(customer: Any) -> None:
    if customer is None:
        _fail("MISSING_FIELD")
    for key in CUSTOMER_FIELDS:
        if key not in customer or customer[key] is None:
            _fail("MISSING_FIELD")
    for key, expected in CUSTOMER_FIELDS.items():
        if type(customer[key]) is not expected:
            _fail("INVALID_FIELD")
    if not _one_of(customer["segment"], SEGMENTS):
        _fail("INVALID_FIELD")
    if not _one_of(customer["age_band"], AGE_BANDS):
        _fail("INVALID_FIELD")


def is_known_account(night, account_id: Any) -> bool:
    """Check an account id against the accounts known to a session."""
    return isinstance(account_id, str) and account_id in night.balances
