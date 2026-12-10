from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field

from .ordering import DEFAULT_GAP_TIMEOUT_MS, OrderedStream
from .rules import _get_fact, all_used_facts, compile_rules, evaluate
from .validation import MONEY_IN, MONEY_OUT, _dt

@dataclass
class Night:
    session_id: str
    config: dict
    balances: dict[str,int]
    default: dict
    rules: list[dict]
    gap_ms: int
    capacity: int
    history: dict[int,dict]=field(default_factory=dict)
    stream: OrderedStream=field(default_factory=OrderedStream)
    frozen: set[str]=field(default_factory=set)
    holds: dict[int,dict]=field(default_factory=dict)
    hold_used: dict[str,int]=field(default_factory=lambda:defaultdict(int))
    confirmed_fraud: set[str]=field(default_factory=set)

    def __post_init__(self):
        self.stream=OrderedStream(gap_ms=self.gap_ms or DEFAULT_GAP_TIMEOUT_MS)

    @property
    def next_seq(self)->int: return self.stream.next_seq

    @property
    def responses(self)->dict: return self.stream.responses

    def update_rules(self, ruleset):
        self.default=ruleset["default"]
        self.rules=compile_rules(ruleset)

    async def enqueue(self,event:dict):
        """Hand a delivery to the ordered stream and await its response."""
        return await self.stream.submit(event,self.process)

    def process(self,event:dict)->tuple[int,dict]:
        typ=event["type"]
        # A start establishes state and compiles the initial rule set.
        if typ=="RULES_UPDATE":
            try: new=compile_rules(event["rules"])
            except Exception: return 422,{"error":"COMPILATION_FAILED"}
            self.default=event["rules"]["default"]; self.rules=new
            self.history[event["seq"]]=event
            return 200,ack()
        if typ=="SESSION_END": self.history[event["seq"]]=event; return 200,ack()
        if typ=="ANALYST_VERDICT":
            self._verdict(event); self.history[event["seq"]]=event; return 200,ack()
        if typ in MONEY_IN:
            self.balances[event["account_id"]]+=event["amount"]
            body={"decision":"APPROVE","reason_codes":["NONE"],"matched_rules":[],"actions":[],"balance_after":self.balances[event["account_id"]],"explanation":"Money received and credited."}
            self.history[event["seq"]]=event; return 200,body
        if typ not in MONEY_OUT:
            self.history[event["seq"]]=event; return 200,ack()
        account=event["account_id"]; amount=event["amount"]
        if account in self.frozen:
            body=base_response("DECLINE","ACCOUNT_FROZEN",f"Account {account} is frozen.",self.balances[account])
        elif self.balances[account] < amount:
            body=base_response("DECLINE","INSUFFICIENT_FUNDS",f"Available balance is lower than {amount}.",self.balances[account])
        else:
            rule_result,_=evaluate(event,self)
            decision=rule_result["decision"]; reason_codes=rule_result["reason_codes"]
            dt=_dt(event["ts"]); hour=dt.strftime("%Y-%m-%dT%H")
            if decision=="HOLD" and self.hold_used[hour]>=self.capacity:
                decision="APPROVE"; reason_codes=["HOLD_CAPACITY_EXCEEDED"]
            actions=[]
            if decision=="DECLINE" and rule_result["freeze"]:
                actions=[{"type":"FREEZE","account_id":account}]; self.frozen.add(account)
            if decision=="APPROVE": self.balances[account]-=amount
            elif decision=="HOLD":
                self.balances[account]-=amount; self.hold_used[hour]+=1
                self.holds[event["seq"]]={"account_id":account,"amount":amount,"event":event,"open":True,"hour":hour}
            fact_names=[k for k in all_used_facts(self.rules) if not k.startswith("event.")]
            facts={k:_get_fact(k,event,self) for k in fact_names}
            fact_text=", ".join(f"{k}={json.dumps(v,ensure_ascii=False,separators=(',',':'))}" for k,v in facts.items())
            if rule_result["matched_rules"]:
                explanation=f"{decision} by {rule_result['matched_rules'][-1]} ({reason_codes[-1]}); facts: {fact_text}."
            else:
                explanation=f"{decision} by default ({reason_codes[-1]}); facts: {fact_text}."
            body={"decision":decision,"reason_codes":reason_codes,"matched_rules":rule_result["matched_rules"],"actions":actions,"balance_after":self.balances[account],"facts":facts,"explanation":explanation}
        self.history[event["seq"]]=event
        if typ=="TRANSFER" and event.get("rail")=="INTERNAL" and body["decision"]=="APPROVE":
            self.balances[event["counterparty"]["account_id"]]+=amount
        return 200,body

    def _verdict(self,event):
        referenced=self.history.get(event["ref_seq"])
        if event["verdict"]=="FRAUD" and referenced and referenced.get("type")=="TRANSFER":
            self.confirmed_fraud.add(referenced["counterparty"]["account_id"])
        hold=self.holds.get(event["ref_seq"])
        if not hold or not hold["open"]: return
        if event["verdict"]=="FRAUD":
            self.balances[hold["account_id"]]+=hold["amount"]
        else:
            if hold["event"]["type"]=="TRANSFER" and hold["event"].get("rail")=="INTERNAL":
                cp=hold["event"]["counterparty"]["account_id"]; self.balances[cp]+=hold["amount"]
        hold["open"]=False

def ack(): return {"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}
def base_response(decision,reason,explanation,balance_after=None):
    body={"decision":decision,"reason_codes":[reason],"matched_rules":[],"actions":[],"explanation":explanation}
    if balance_after is not None: body["balance_after"]=balance_after
    return body
