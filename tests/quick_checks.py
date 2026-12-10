import sys, time, threading, requests

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
SID = f"T-{int(time.time())}"
passed = failed = 0

def ts(n):
    return f"2026-12-10T23:{n // 60:02d}:{n % 60:02d}+06:00"

CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35",
        "account_age_days": 1000, "last_active_days": 1,
        "avg_monthly_out": 30000, "home_geo": "Dhaka"}

def transfer(seq, amount):
    return {"session_id": SID, "seq": seq, "type": "TRANSFER", "ts": ts(seq),
            "received_at": ts(seq), "customer": CUST, "account_id": "A-1",
            "amount": amount, "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {"account_id": "X-1", "bank": "B", "name": "N",
                             "first_seen": None}}

def post(ev):
    r = requests.post(BASE + "/decide", json=ev, timeout=10)
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, None

def check(name, cond, info=""):
    global passed, failed
    if cond:
        passed += 1; print("PASS", name)
    else:
        failed += 1; print("FAIL", name, info)

start = {"session_id": SID, "seq": 1, "type": "SESSION_START", "ts": ts(1),
         "received_at": ts(1),
         "config": {"night_start": ts(0), "night_end": "2026-12-11T04:00:00+06:00",
                    "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
                    "accounts": [{"account_id": "A-1", "customer_id": "C-1",
                                  "balance": 80000}],
                    "rules": {"version": "R-1",
                              "default": {"decision": "APPROVE", "reason": "NONE"},
                              "rules": []}}}
s, b = post(start)
check("session start", s == 200 and b and b.get("decision") == "ACK", (s, b))

# 1. double-spend: 10 concurrent transfers of 50000 from balance 80000
res = {}
def run(seq):
    res[seq] = post(transfer(seq, 50000))
ths = []
for seq in range(2, 12):
    t = threading.Thread(target=run, args=(seq,)); t.start(); ths.append(t)
    time.sleep(0.02)
for t in ths: t.join()
approved = [q for q, (s, b) in res.items() if s == 200 and b["decision"] == "APPROVE"]
check("double-spend: exactly 1 approved", len(approved) == 1, approved)
others = [b for q, (s, b) in res.items() if q not in approved]
check("rest INSUFFICIENT_FUNDS",
      all(o and o["decision"] == "DECLINE" and o["reason_codes"] == ["INSUFFICIENT_FUNDS"]
          for o in others), others[:1])
if approved:
    check("balance_after 30000", res[approved[0]][1].get("balance_after") == 30000,
          res[approved[0]][1])

# 2. duplicate returns the exact first answer
first = res[2][1]
s, b = post(transfer(2, 50000))
check("duplicate same response", s == 200 and b == first, (s, b))

# 3. same seq, different payload
s, b = post(transfer(2, 1))
check("payload mismatch 409", s == 409 and b == {"error": "PAYLOAD_MISMATCH"}, (s, b))

# 4. validation errors must not consume the seq
bad = transfer(12, 100); del bad["amount"]
s, b = post(bad)
check("missing field 400", s == 400 and b == {"error": "MISSING_FIELD"}, (s, b))
bad = transfer(12, -5)
s, b = post(bad)
check("invalid amount 400", s == 400 and b == {"error": "INVALID_FIELD"}, (s, b))
s, b = post(transfer(12, 100))
check("valid seq 12 after 400 works",
      s == 200 and b["decision"] == "APPROVE" and b.get("balance_after") == 29900, (s, b))

# 5. unknown session / unknown type
ev = transfer(2, 100); ev["session_id"] = "NOPE-" + SID
s, b = post(ev)
check("unknown session 400", s == 400 and b == {"error": "UNKNOWN_SESSION"}, (s, b))
ev = transfer(13, 100); ev["type"] = "WHATEVER"
s, b = post(ev)
check("unknown type 400", s == 400 and b == {"error": "UNKNOWN_TYPE"}, (s, b))

# 6. malformed JSON
r = requests.post(BASE + "/decide", data="{not json", timeout=10,
                  headers={"Content-Type": "application/json"})
check("malformed json 400", r.status_code == 400 and r.json() == {"error": "MALFORMED_JSON"},
      (r.status_code, r.text))

print(f"\n{passed} passed, {failed} failed")