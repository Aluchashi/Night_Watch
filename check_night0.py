"""Replay Night 0 against a running local Night Watch API and compare responses."""
import concurrent.futures
import copy
import json
import os
import time
import urllib.error
import urllib.request
import uuid

BASE = os.environ.get("NIGHT_WATCH_URL", "http://127.0.0.1:8000")
FIXTURE = "Night_Watch_Night_0.json"


def post(event):
    req = urllib.request.Request(
        BASE + "/decide",
        data=json.dumps(event, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as response:
            raw = response.read().decode("utf-8")
            return response.status, json.loads(raw)
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def main():
    with open(FIXTURE, encoding="utf-8") as f:
        night = json.load(f)
    sid = "NIGHT0-CHECK-" + uuid.uuid4().hex[:12]
    deliveries = copy.deepcopy(night["deliveries"])
    by_seq = {d["event"]["seq"]: d for d in deliveries}
    for d in deliveries:
        d["event"]["session_id"] = sid

    health_req = urllib.request.Request(BASE + "/health")
    with urllib.request.urlopen(health_req, timeout=5) as r:
        health = json.loads(r.read().decode("utf-8"))
    if r.status != 200 or health != {"status": "ok"}:
        raise RuntimeError(f"Health check failed: {r.status} {health}")

    results = {}
    # The sequential prefix is sent in order, stopping before the out-of-order wave.
    ooo_delivery = next((d for d in deliveries if d.get("wave") == "ooo"), None)
    first_ooo_seq = ooo_delivery["event"]["seq"] if ooo_delivery else None
    for d in deliveries:
        if d.get("wave") == "ooo":
            continue
        if first_ooo_seq is not None and d["event"]["seq"] > first_ooo_seq:
            continue
        results[d["event"]["seq"]] = post(d["event"])

    # Deliver each declared out-of-order wave in the grader's order, concurrently.
    for wave in night.get("waves", []):
        if wave.get("kind") != "ooo":
            continue
        ordered = [by_seq[n] for n in wave["order"]]
        def delayed_send(item):
            time.sleep(item[0] * 0.05)
            return item[1]["event"]["seq"], post(item[1]["event"])
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(ordered)) as pool:
            for seq, answer in pool.map(delayed_send, enumerate(ordered)):
                results[seq] = answer

    # Finish the tail in sequence after the wave has drained.
    completed = set(results)
    for d in deliveries:
        seq = d["event"]["seq"]
        if seq not in completed:
            results[seq] = post(d["event"])

    passed = 0
    for d in deliveries:
        seq = d["event"]["seq"]
        status, body = results[seq]
        expected_status, expected_body = d["status"], d["body"]
        ok = status == expected_status and body == expected_body
        passed += int(ok)
        label = "PASS" if ok else "FAIL"
        print(f"{label} seq={seq} {d['event']['type']} status={status}")
        if not ok:
            print("  expected:", json.dumps(expected_body, ensure_ascii=False, sort_keys=True))
            print("  actual:  ", json.dumps(body, ensure_ascii=False, sort_keys=True))
    print(f"\nNight {night['night']}: {passed}/{len(deliveries)} expected responses matched")
    return 0 if passed == len(deliveries) else 1


if __name__ == "__main__":
    raise SystemExit(main())
