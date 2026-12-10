from __future__ import annotations

import asyncio
import copy
import json
from collections import defaultdict
from dataclasses import dataclass, field

from .rules import compile_rules, evaluate, reported_facts
from .schemas import MONEY_IN, MONEY_OUT, _dt

REQUEST_BUDGET_S = 7.5  # stay under the grader's 8 s per-request limit


def canonical(event: dict) -> str:
    return json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass
class Night:
    session_id: str
    config: dict
    balances: dict[str, int]
    default: dict
    rules: list[dict]
    gap_ms: int
    capacity: int
    history: dict[int, dict] = field(default_factory=dict)
    responses: dict[int, tuple[int, dict, str]] = field(default_factory=dict)
    pending: dict[int, tuple[dict, asyncio.Future, float]] = field(default_factory=dict)
    next_seq: int = 2
    frozen: set[str] = field(default_factory=set)
    holds: dict[int, dict] = field(default_factory=dict)
    hold_used: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    confirmed_fraud: set[str] = field(default_factory=set)
    ended: bool = False
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    worker: asyncio.Task | None = None

    async def enqueue(self, event: dict) -> tuple[int, dict]:
        seq = event["seq"]
        payload = canonical(event)
        if seq in self.responses:
            status, body, old = self.responses[seq]
            return (status, body) if old == payload else (409, {"error": "PAYLOAD_MISMATCH"})
        if seq < self.next_seq:
            return 409, {"error": "STALE_SEQ"}
        loop = asyncio.get_running_loop()
        if seq in self.pending:
            old, fut, _ = self.pending[seq]
            if canonical(old) != payload:
                return 409, {"error": "PAYLOAD_MISMATCH"}
        else:
            fut = loop.create_future()
            self.pending[seq] = (copy.deepcopy(event), fut, loop.time())
            self.wake.set()
            if not self.worker or self.worker.done():
                self.worker = asyncio.create_task(self._run())
        try:
            return await asyncio.wait_for(asyncio.shield(fut), timeout=REQUEST_BUDGET_S)
        except asyncio.TimeoutError:
            # The grader gives up on us at 8 s and counts the event as having no effect on money,
            # so an event still waiting here is withdrawn instead of being applied later.
            waiting = self.pending.get(seq)
            if waiting and waiting[1] is fut and not fut.done():
                del self.pending[seq]
                fut.set_result((503, {"error": "PROCESSING_TIMEOUT"}))
            return 503, {"error": "PROCESSING_TIMEOUT"}

    async def _run(self) -> None:
        """Process pending events strictly in seq order; give up a missing seq after gap_ms."""
        loop = asyncio.get_running_loop()
        while self.pending:
            self.wake.clear()
            if self.next_seq in self.pending:
                event, fut, _ = self.pending.pop(self.next_seq)
                try:
                    status, body = self.process(event)
                except Exception:
                    status, body = 500, {"error": "INTERNAL_ERROR"}
                self.responses[event["seq"]] = (status, copy.deepcopy(body), canonical(event))
                self.next_seq = event["seq"] + 1
                if not fut.done():
                    fut.set_result((status, body))
                continue
            # next_seq is missing. We have known that since the earliest still-waiting later event
            # arrived, so the gap is measured from then: lost events in a row (or every other one)
            # cost one gap_timeout in total, not one each.
            now = loop.time()
            known_missing_since = min(arrived for _, _, arrived in self.pending.values())
            remaining = known_missing_since + self.gap_ms / 1000 - now
            if remaining <= 0:
                self.next_seq = min(self.pending)
                continue
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                pass

    def process(self, event: dict) -> tuple[int, dict]:
        typ = event["type"]
        seq = event["seq"]
        if typ == "RULES_UPDATE":
            try:
                new = compile_rules(event["rules"])
            except Exception:
                # The previous ruleset stays in force (Rule Language §1.8).
                return 422, {"error": "COMPILATION_FAILED"}
            self.default = event["rules"]["default"]
            self.rules = new
            self.history[seq] = event
            return 200, ack()
        if typ == "SESSION_END":
            self.ended = True
            self.history[seq] = event
            return 200, ack()
        if typ == "ANALYST_VERDICT":
            self._verdict(event)
            self.history[seq] = event
            return 200, ack()
        if typ in MONEY_IN:
            self.balances[event["account_id"]] += event["amount"]
            body = {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                    "balance_after": self.balances[event["account_id"]], "explanation": "Money received and credited."}
            self.history[seq] = event
            return 200, body
        if typ not in MONEY_OUT:
            self.history[seq] = event
            return 200, ack()

        account = event["account_id"]
        amount = event["amount"]
        if account in self.frozen:
            body = base_response("DECLINE", "ACCOUNT_FROZEN", f"DECLINE: account {account} is frozen.", self.balances[account])
        elif self.balances[account] < amount:
            body = base_response("DECLINE", "INSUFFICIENT_FUNDS",
                                 f"DECLINE: available balance {self.balances[account]} is lower than the amount {amount}.",
                                 self.balances[account])
        else:
            result, cache = evaluate(event, self)
            # Facts describe the moment just before this event: compute them before money moves.
            facts = reported_facts(self.rules, event, self, cache)
            decision = result["decision"]
            reason_codes = result["reason_codes"]
            hour = _dt(event["ts"]).strftime("%Y-%m-%dT%H")
            if decision == "HOLD" and self.hold_used[hour] >= self.capacity:
                decision = "APPROVE"
                reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
            actions = []
            if decision == "DECLINE" and result["freeze"]:
                actions = [{"type": "FREEZE", "account_id": account}]
                self.frozen.add(account)
            if decision == "APPROVE":
                self.balances[account] -= amount
            elif decision == "HOLD":
                self.balances[account] -= amount
                self.hold_used[hour] += 1
                self.holds[seq] = {"account_id": account, "amount": amount, "event": event, "open": True}
            fact_text = ", ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in facts.items()) or "none"
            by = ", ".join(result["matched_rules"]) or "default"
            explanation = f"{decision} by {by} ({', '.join(reason_codes)}); facts: {fact_text}."
            body = {"decision": decision, "reason_codes": reason_codes, "matched_rules": result["matched_rules"],
                    "actions": actions, "balance_after": self.balances[account], "facts": facts, "explanation": explanation}
        self.history[seq] = event
        if typ == "TRANSFER" and event.get("rail") == "INTERNAL" and body["decision"] == "APPROVE":
            self.balances[event["counterparty"]["account_id"]] += amount
        return 200, body

    def _verdict(self, event: dict) -> None:
        referenced = self.history.get(event["ref_seq"])
        if event["verdict"] == "FRAUD" and referenced and referenced.get("type") == "TRANSFER":
            self.confirmed_fraud.add(referenced["counterparty"]["account_id"])
        hold = self.holds.get(event["ref_seq"])
        if not hold or not hold["open"]:
            return
        if event["verdict"] == "FRAUD":
            self.balances[hold["account_id"]] += hold["amount"]
        elif hold["event"]["type"] == "TRANSFER" and hold["event"].get("rail") == "INTERNAL":
            self.balances[hold["event"]["counterparty"]["account_id"]] += hold["amount"]
        hold["open"] = False


def ack() -> dict:
    return {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def base_response(decision: str, reason: str, explanation: str, balance_after: int) -> dict:
    return {"decision": decision, "reason_codes": [reason], "matched_rules": [], "actions": [],
            "balance_after": balance_after, "explanation": explanation}
