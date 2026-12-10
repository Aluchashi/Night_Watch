from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field

from .ordering import DEFAULT_GAP_TIMEOUT_MS, OrderedStream
from .rules import compile_rules, evaluate, reported_facts
from .validation import MONEY_IN, MONEY_OUT, _dt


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
    stream: OrderedStream = field(default_factory=OrderedStream)
    frozen: set[str] = field(default_factory=set)
    holds: dict[int, dict] = field(default_factory=dict)
    hold_used: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    confirmed_fraud: set[str] = field(default_factory=set)
    ended: bool = False

    def __post_init__(self):
        self.stream = OrderedStream(gap_ms=self.gap_ms or DEFAULT_GAP_TIMEOUT_MS)

    @property
    def next_seq(self) -> int:
        return self.stream.next_seq

    @property
    def responses(self) -> dict:
        return self.stream.responses

    def update_rules(self, ruleset):
        self.default = ruleset["default"]
        self.rules = compile_rules(ruleset)

    async def enqueue(self, event: dict):
        """Hand a delivery to the ordered stream and await its response."""
        return await self.stream.submit(event, self.process)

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


def base_response(decision: str, reason: str, explanation: str, balance_after: int | None = None) -> dict:
    body = {"decision": decision, "reason_codes": [reason], "matched_rules": [], "actions": [], "explanation": explanation}
    if balance_after is not None:
        body["balance_after"] = balance_after
    return body
