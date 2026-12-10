"""Small deterministic ordering/ledger regression test; no HTTP server needed."""
import asyncio
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nightwatch.engine import Night
from nightwatch.rules import compile_rules


def transfer(seq, amount):
    return {
        "session_id": "SHORT", "seq": seq, "type": "TRANSFER",
        "ts": "2026-12-10T22:30:00+06:00", "received_at": "2026-12-10T22:30:00+06:00",
        "account_id": "A-1", "amount": amount, "rail": "NPSB",
        "counterparty": {"account_id": "X-1"},
    }


async def short_night():
    ruleset = {
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-FREEZE", "priority": 1, "enabled": True,
                   "text": "Decline it as an account takeover and freeze the account when the amount is 50000 Taka."}],
    }
    night = Night("SHORT", {}, {"A-1": 100_000}, ruleset["default"], compile_rules(ruleset), 1500, 5)

    status, first = await night.enqueue(transfer(2, 10_000))
    assert status == 200 and first["decision"] == "APPROVE" and night.balances["A-1"] == 90_000

    # Exact duplicates reuse their stored response; a changed payload cannot double-spend.
    assert await night.enqueue(transfer(2, 10_000)) == (status, first)
    assert await night.enqueue(transfer(2, 9_999)) == (409, {"error": "PAYLOAD_MISMATCH"})
    assert night.balances["A-1"] == 90_000

    # seq=3 is lost.  seq=4 advances only after the configured 1500 ms gap.
    status, frozen = await night.enqueue(transfer(4, 50_000))
    assert status == 200 and frozen["decision"] == "DECLINE"
    assert await night.enqueue(transfer(3, 1)) == (409, {"error": "STALE_SEQ"})

    # A later transfer is blocked by the freeze and does not change the ledger.
    status, later = await night.enqueue(transfer(5, 1))
    assert status == 200 and later["decision"] == "DECLINE"
    assert later["reason_codes"] == ["ACCOUNT_FROZEN"] and night.balances["A-1"] == 90_000


if __name__ == "__main__":
    asyncio.run(short_night())
    print("short night: PASS (duplicate, loss, double-spend, freeze)")
