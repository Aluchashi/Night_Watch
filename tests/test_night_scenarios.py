"""Small self-made night that exercises the ordering and validation contract.

The scenarios are the ones that are easy to get wrong:

``duplicate``
    The same delivery twice replays the first answer verbatim; a *different*
    payload for the same sequence number is a ``409 PAYLOAD_MISMATCH``.
``lost event``
    A sequence number that never arrives is skipped after the gap window and
    a late arrival for it is a ``409 STALE_SEQ``.
``double spend``
    Two money-out events that together exceed the balance: the first is
    approved, the second is declined for insufficient funds.
``freeze then transfer``
    A rule that freezes the account makes the next transfer decline, and the
    frozen account keeps its balance.

Every check runs against the ASGI app in process, so no server is needed::

    python tests/test_night_scenarios.py
"""

from __future__ import annotations

import asyncio
import copy
import json
import sys
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import httpx  # noqa: E402

from nightwatch.api import app  # noqa: E402

TS = "2026-12-10T{time}+06:00"


def at(hour: int, minute: int = 0) -> str:
    return TS.format(time=f"{hour:02d}:{minute:02d}:00")


CUSTOMER = {
    "id": "C-900",
    "segment": "SALARIED",
    "age_band": "26-35",
    "avg_monthly_out": 30000,
    "home_geo": "Rajshahi",
    "account_age_days": 1460,
    "last_active_days": 1,
}

CONFIG = {
    "night_start": at(22, 30),
    "night_end": at(4, 0),
    "hold_capacity_per_hour": 5,
    "gap_timeout_ms": 1500,
    "accounts": [{"account_id": "A-900", "customer_id": "C-900", "balance": 50000}],
    "rules": {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [],
    },
}

#: A rule that freezes the account on a large transfer to a new payee.
FREEZE_RULES = {
    "version": "R-2",
    "default": {"decision": "APPROVE", "reason": "NONE"},
    "rules": [
        {
            "id": "R-FRZ-01",
            "priority": 10,
            "enabled": True,
            "text": (
                "If the amount is 40000 Taka or more, decline it and freeze the account."
            ),
        }
    ],
}


def session_start(session_id: str, seq: int = 1, config: dict | None = None) -> dict:
    return {
        "session_id": session_id,
        "seq": seq,
        "received_at": at(22, 30),
        "ts": at(22, 30),
        "type": "SESSION_START",
        "config": copy.deepcopy(config or CONFIG),
    }


def transfer(
    session_id: str,
    seq: int,
    amount: int,
    *,
    hour: int = 23,
    minute: int = 0,
    account_id: str = "A-900",
    rail: str = "NPSB",
    payee: str = "X-900",
) -> dict:
    return {
        "session_id": session_id,
        "seq": seq,
        "received_at": at(hour, minute),
        "ts": at(hour, minute),
        "type": "TRANSFER",
        "customer": copy.deepcopy(CUSTOMER),
        "account_id": account_id,
        "rail": rail,
        "device_id": "D-900",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": payee,
            "bank": "Eastern Bank",
            "name": "Rakib Traders",
            "first_seen": None,
        },
        "amount": amount,
        "memo": "invoice",
    }


# --------------------------------------------------------------------- client


class Client:
    """Thin ASGI client used by every scenario."""

    def __init__(self) -> None:
        self._transport = httpx.ASGITransport(app=app)

    async def post(self, event) -> tuple[int, dict]:
        async with httpx.AsyncClient(
            transport=self._transport, base_url="http://nightwatch"
        ) as client:
            if isinstance(event, (bytes, str)):
                response = await client.post(
                    "/decide", content=event, headers={"Content-Type": "application/json"}
                )
            else:
                response = await client.post("/decide", json=event)
            return response.status_code, response.json()

    async def post_raw(self, body: str) -> tuple[int, dict]:
        return await self.post(body)


# ------------------------------------------------------------------ assertions


class CheckFailed(Exception):
    pass


def check(condition: bool, message: str) -> None:
    if not condition:
        raise CheckFailed(message)


def check_equal(actual, expected, message: str) -> None:
    if actual != expected:
        raise CheckFailed(f"{message}: expected {expected!r}, got {actual!r}")


# ------------------------------------------------------------------- scenarios


async def scenario_duplicate(client: Client) -> list[str]:
    """A repeated delivery replays; a changed payload for the same seq conflicts."""
    sid = "DUP-" + uuid.uuid4().hex[:8]
    notes = []

    status, body = await client.post(session_start(sid))
    check_equal(status, 200, "start status")
    check_equal(body["decision"], "ACK", "start decision")

    event = transfer(sid, 2, 10000)
    status, first = await client.post(event)
    check_equal(status, 200, "transfer status")
    check_equal(first["decision"], "APPROVE", "transfer decision")
    check_equal(first["balance_after"], 40000, "balance after transfer")
    notes.append("first delivery approved, balance 40000")

    # The exact same delivery replays the stored answer.
    status, replay = await client.post(copy.deepcopy(event))
    check_equal(status, 200, "duplicate status")
    check_equal(replay, first, "duplicate body must equal the original body")
    notes.append("duplicate replayed the stored body verbatim")

    # The same sequence number with a different payload is a conflict.
    conflicting = transfer(sid, 2, 9999)
    status, conflict = await client.post(conflicting)
    check_equal(status, 409, "mismatch status")
    check_equal(conflict["error"], "PAYLOAD_MISMATCH", "mismatch error code")
    notes.append("different payload for the same seq -> 409 PAYLOAD_MISMATCH")

    # The replayed transfer must not have moved money twice.
    status, after = await client.post(transfer(sid, 3, 1))
    check_equal(after["balance_after"], 39999, "balance after a second transfer")
    notes.append("balance moved only once (40000 -> 39999)")
    return notes


async def scenario_lost_event(client: Client) -> list[str]:
    """A missing sequence number is skipped; a late arrival is stale."""
    sid = "LOST-" + uuid.uuid4().hex[:8]
    notes = []

    status, _ = await client.post(session_start(sid))
    check_equal(status, 200, "start status")

    # seq 2 never arrives.  seq 3 arrives and has to wait for the gap window.
    status, body = await client.post(transfer(sid, 3, 5000, hour=23, minute=5))
    check_equal(status, 200, "status of the event after the gap")
    check_equal(body["decision"], "APPROVE", "decision of the event after the gap")
    notes.append("seq 3 processed after the 1500 ms gap window")

    # The skipped seq 2 turns up late: its slot was given away.
    status, stale = await client.post(transfer(sid, 2, 5000, hour=23, minute=1))
    check_equal(status, 409, "late arrival status")
    check_equal(stale["error"], "STALE_SEQ", "late arrival error code")
    notes.append("late arrival for the skipped seq -> 409 STALE_SEQ")

    # The skipped event must not have moved money.
    status, after = await client.post(transfer(sid, 4, 1, hour=23, minute=10))
    check_equal(after["balance_after"], 44999, "balance after the skipped event")
    notes.append("the skipped event never moved money (50000 -> 44999)")
    return notes


async def scenario_double_spend(client: Client) -> list[str]:
    """Two money-out events that together exceed the balance."""
    sid = "SPEND-" + uuid.uuid4().hex[:8]
    notes = []

    status, _ = await client.post(session_start(sid))
    check_equal(status, 200, "start status")

    status, first = await client.post(transfer(sid, 2, 30000))
    check_equal(status, 200, "first transfer status")
    check_equal(first["decision"], "APPROVE", "first transfer decision")
    check_equal(first["balance_after"], 20000, "balance after the first transfer")
    notes.append("first transfer 30000 approved, balance 20000")

    status, second = await client.post(transfer(sid, 3, 30000, minute=5))
    check_equal(status, 200, "second transfer status")
    check_equal(second["decision"], "DECLINE", "second transfer decision")
    check_equal(second["reason_codes"][0], "INSUFFICIENT_FUNDS", "second transfer reason")
    check_equal(second["balance_after"], 20000, "balance after the declined transfer")
    notes.append("second transfer 30000 declined, balance stays 20000")
    return notes


async def scenario_freeze_then_transfer(client: Client) -> list[str]:
    """A rule that freezes the account blocks the next transfer."""
    sid = "FRZ-" + uuid.uuid4().hex[:8]
    notes = []

    status, _ = await client.post(session_start(sid))
    check_equal(status, 200, "start status")

    # Install the freeze rule.
    status, body = await client.post(
        {
            "session_id": sid,
            "seq": 2,
            "received_at": at(22, 40),
            "ts": at(22, 40),
            "type": "RULES_UPDATE",
            "rules": copy.deepcopy(FREEZE_RULES),
        }
    )
    check_equal(status, 200, "rules update status")
    notes.append("freeze rule installed via RULES_UPDATE")

    # A large transfer declines and freezes the account.
    status, body = await client.post(transfer(sid, 3, 40000, hour=23, minute=0))
    check_equal(status, 200, "freeze transfer status")
    check_equal(body["decision"], "DECLINE", "freeze transfer decision")
    check_equal(body["actions"][0]["type"], "FREEZE", "freeze action")
    check_equal(body["balance_after"], 50000, "balance after the declined transfer")
    notes.append("40000 transfer declined and account frozen, balance 50000")

    # The next transfer is declined because the account is frozen.
    status, body = await client.post(transfer(sid, 4, 1000, hour=23, minute=5))
    check_equal(status, 200, "post-freeze transfer status")
    check_equal(body["decision"], "DECLINE", "post-freeze transfer decision")
    check_equal(body["reason_codes"][0], "ACCOUNT_FROZEN", "post-freeze transfer reason")
    check_equal(body["balance_after"], 50000, "balance after the frozen transfer")
    notes.append("transfer after the freeze declined, balance stays 50000")
    return notes


async def scenario_validation(client: Client) -> list[str]:
    """The validation contract: every code, and no state change on a 400."""
    sid = "VAL-" + uuid.uuid4().hex[:8]
    notes = []

    status, _ = await client.post(session_start(sid))
    check_equal(status, 200, "start status")

    # A body that is not JSON at all.
    status, body = await client.post_raw("{not json")
    check_equal(status, 400, "malformed json status")
    check_equal(body["error"], "MALFORMED_JSON", "malformed json code")
    notes.append("non-JSON body -> 400 MALFORMED_JSON")

    # A missing required field.
    broken = transfer(sid, 2, 1000)
    del broken["amount"]
    status, body = await client.post(broken)
    check_equal(status, 400, "missing field status")
    check_equal(body["error"], "MISSING_FIELD", "missing field code")
    notes.append("absent amount -> 400 MISSING_FIELD")

    # A null required field counts as missing.
    broken = transfer(sid, 2, 1000)
    broken["amount"] = None
    status, body = await client.post(broken)
    check_equal(status, 400, "null field status")
    check_equal(body["error"], "MISSING_FIELD", "null field code")
    notes.append("null amount -> 400 MISSING_FIELD")

    # A field of the wrong type.
    broken = transfer(sid, 2, 1000)
    broken["amount"] = "1000"
    status, body = await client.post(broken)
    check_equal(status, 400, "invalid field status")
    check_equal(body["error"], "INVALID_FIELD", "invalid field code")
    notes.append("string amount -> 400 INVALID_FIELD")

    # An unknown event type.
    broken = transfer(sid, 2, 1000)
    broken["type"] = "TELEPORT"
    status, body = await client.post(broken)
    check_equal(status, 400, "unknown type status")
    check_equal(body["error"], "UNKNOWN_TYPE", "unknown type code")
    notes.append("unknown type -> 400 UNKNOWN_TYPE")

    # An unknown session.
    broken = transfer("NO-SUCH-SESSION", 2, 1000)
    status, body = await client.post(broken)
    check_equal(status, 400, "unknown session status")
    check_equal(body["error"], "UNKNOWN_SESSION", "unknown session code")
    notes.append("unknown session -> 400 UNKNOWN_SESSION")

    # An unknown account.
    broken = transfer(sid, 2, 1000, account_id="A-NOPE")
    status, body = await client.post(broken)
    check_equal(status, 400, "unknown account status")
    check_equal(body["error"], "UNKNOWN_ACCOUNT", "unknown account code")
    notes.append("unknown account -> 400 UNKNOWN_ACCOUNT")

    # None of the 400s may consume a sequence number or move money.
    status, body = await client.post(transfer(sid, 2, 1000))
    check_equal(status, 200, "seq 2 after the rejected deliveries")
    check_equal(body["decision"], "APPROVE", "seq 2 decision")
    check_equal(body["balance_after"], 49000, "balance after seq 2")
    notes.append("seq 2 still accepted after seven 400s, balance 49000")
    return notes


async def scenario_compilation_failure(client: Client) -> list[str]:
    """A rule set that cannot be compiled answers 422 and consumes the seq."""
    sid = "CC-" + uuid.uuid4().hex[:8]
    notes = []

    broken_rules = copy.deepcopy(FREEZE_RULES)
    broken_rules["rules"][0]["text"] = "flibbertigibbet the wombat"
    status, body = await client.post(session_start(sid, config={**CONFIG, "rules": broken_rules}))
    check_equal(status, 422, "compilation failure status")
    check_equal(body["error"], "COMPILATION_FAILED", "compilation failure code")
    notes.append("untranslatable rule text -> 422 COMPILATION_FAILED")

    # The sequence number was consumed, so seq 2 is the next expected event.
    status, body = await client.post(transfer(sid, 2, 1000))
    check_equal(status, 200, "status after a 422")
    check_equal(body["decision"], "APPROVE", "decision after a 422")
    notes.append("seq 2 processed normally after the 422")
    return notes


# ---------------------------------------------------------------------- runner


SCENARIOS = [
    ("duplicate", scenario_duplicate),
    ("lost event", scenario_lost_event),
    ("double spend", scenario_double_spend),
    ("freeze then transfer", scenario_freeze_then_transfer),
    ("validation", scenario_validation),
    ("compilation failure", scenario_compilation_failure),
]


async def run() -> int:
    client = Client()
    failures = 0
    for name, scenario in SCENARIOS:
        print(f"\n=== {name} ===")
        try:
            notes = await scenario(client)
        except CheckFailed as exc:
            failures += 1
            print(f"FAIL {name}: {exc}")
            continue
        for note in notes:
            print(f"  ok  {note}")
        print(f"PASS {name}")
    print(f"\n{len(SCENARIOS) - failures}/{len(SCENARIOS)} scenarios passed")
    return 1 if failures else 0


def main() -> int:
    return asyncio.run(run())


if __name__ == "__main__":
    raise SystemExit(main())
