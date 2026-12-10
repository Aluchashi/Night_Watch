"""Replay Night 0 against the Night Watch API and diff the responses.

The fixture (``Night_Watch_Night_0.json``) declares, for every delivery, the
HTTP status and the exact response body the grader expects.  This script
replays the night in the declared waves, compares status and body field by
field and prints a diff for every mismatch.

Usage::

    # against a running server
    python tests/replay_night0.py

    # against an in-process app (no server needed)
    python tests/replay_night0.py --in-process
"""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import copy
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE = REPO_ROOT / "Night_Watch_Night_0.json"
BASE = os.environ.get("NIGHT_WATCH_URL", "http://127.0.0.1:8000")


# ---------------------------------------------------------------- transport


def post(base: str, event: dict) -> tuple[int, dict]:
    """POST one delivery and return ``(status, body)``."""
    request = urllib.request.Request(
        base + "/decide",
        data=json.dumps(event, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


async def post_async(event: dict) -> tuple[int, dict]:
    """In-process variant that calls the ASGI app directly."""
    import httpx

    from nightwatch.api import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://nightwatch") as client:
        response = await client.post("/decide", json=event)
        return response.status_code, response.json()


# ------------------------------------------------------------------- diffing


def diff(expected, actual, path: str = "") -> list[str]:
    """Return a list of human readable differences between two JSON values."""
    if type(expected) is not type(actual) and not (
        isinstance(expected, (int, float))
        and isinstance(actual, (int, float))
        and not isinstance(expected, bool)
        and not isinstance(actual, bool)
    ):
        return [f"{path or '<root>'}: expected {expected!r}, got {actual!r}"]
    if isinstance(expected, dict):
        problems = []
        for key in sorted(set(expected) | set(actual)):
            if key not in expected:
                problems.append(f"{path}.{key}: unexpected key, got {actual[key]!r}")
            elif key not in actual:
                problems.append(f"{path}.{key}: missing key, expected {expected[key]!r}")
            else:
                problems.extend(diff(expected[key], actual[key], f"{path}.{key}"))
        return problems
    if isinstance(expected, list):
        if len(expected) != len(actual):
            return [f"{path}: expected {len(expected)} items, got {len(actual)}"]
        problems = []
        for index, (exp, act) in enumerate(zip(expected, actual)):
            problems.extend(diff(exp, act, f"{path}[{index}]"))
        return problems
    if expected != actual:
        return [f"{path or '<root>'}: expected {expected!r}, got {actual!r}"]
    return []


# ----------------------------------------------------------------- replaying


def build_night(fixture: dict, session_id: str) -> list[dict]:
    """Copy the fixture deliveries and stamp them with a fresh session id."""
    deliveries = copy.deepcopy(fixture["deliveries"])
    for delivery in deliveries:
        delivery["event"]["session_id"] = session_id
    return deliveries


def _prefix_and_wave(deliveries: list[dict], fixture: dict):
    """Split the deliveries into the sequential prefix and the wave members."""
    wave_seqs = {seq for wave in fixture.get("waves", []) for seq in wave.get("order", [])}
    wave_start = min(wave_seqs) if wave_seqs else None
    prefix = [
        delivery
        for delivery in deliveries
        if delivery["event"]["seq"] not in wave_seqs
        and (wave_start is None or delivery["event"]["seq"] < wave_start)
    ]
    return prefix, wave_seqs


def replay_http(fixture: dict, base: str, session_id: str) -> dict[int, tuple[int, dict]]:
    """Replay the night over HTTP in the declared wave order."""
    deliveries = build_night(fixture, session_id)
    by_seq = {d["event"]["seq"]: d for d in deliveries}
    prefix, wave_seqs = _prefix_and_wave(deliveries, fixture)
    results: dict[int, tuple[int, dict]] = {}

    # The sequential prefix runs up to (not including) the first out-of-order
    # delivery, so the gap window really opens.
    for delivery in prefix:
        results[delivery["event"]["seq"]] = post(base, delivery["event"])

    # Every declared out-of-order wave is delivered concurrently, in the
    # grader's order.
    for wave in fixture.get("waves", []):
        if wave.get("kind") != "ooo":
            continue
        ordered = [by_seq[seq] for seq in wave["order"]]

        def delayed_send(item):
            time.sleep(item[0] * 0.05)
            return item[1]["event"]["seq"], post(base, item[1]["event"])

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(ordered)) as pool:
            for seq, answer in pool.map(delayed_send, enumerate(ordered)):
                results[seq] = answer

    # The tail follows once the wave has drained.
    for delivery in deliveries:
        seq = delivery["event"]["seq"]
        if seq not in results and seq not in wave_seqs:
            results[seq] = post(base, delivery["event"])
    return results


async def replay_in_process(fixture: dict, session_id: str) -> dict[int, tuple[int, dict]]:
    """Replay the night against the ASGI app, concurrently for the wave."""
    deliveries = build_night(fixture, session_id)
    by_seq = {d["event"]["seq"]: d for d in deliveries}
    prefix, wave_seqs = _prefix_and_wave(deliveries, fixture)
    results: dict[int, tuple[int, dict]] = {}

    for delivery in prefix:
        results[delivery["event"]["seq"]] = await post_async(delivery["event"])

    for wave in fixture.get("waves", []):
        if wave.get("kind") != "ooo":
            continue
        ordered = [by_seq[seq] for seq in wave["order"]]

        async def delayed_send(item):
            await asyncio.sleep(item[0] * 0.05)
            return item[1]["event"]["seq"], await post_async(item[1]["event"])

        for seq, answer in await asyncio.gather(
            *(delayed_send(item) for item in enumerate(ordered))
        ):
            results[seq] = answer

    for delivery in deliveries:
        seq = delivery["event"]["seq"]
        if seq not in results and seq not in wave_seqs:
            results[seq] = await post_async(delivery["event"])
    return results


# ------------------------------------------------------------------ reporting


def report(fixture: dict, results: dict[int, tuple[int, dict]]) -> int:
    """Compare every delivery against the fixture and print the diff."""
    passed = 0
    failures = 0
    for delivery in fixture["deliveries"]:
        seq = delivery["event"]["seq"]
        status, body = results.get(seq, (0, None))
        expected_status, expected_body = delivery["status"], delivery["body"]
        problems: list[str] = []
        if status != expected_status:
            problems.append(f"status: expected {expected_status}, got {status}")
        problems.extend(diff(expected_body, body))
        if problems:
            failures += 1
            print(f"FAIL seq={seq} type={delivery['event']['type']}")
            for problem in problems:
                print(f"  - {problem}")
            print(f"  expected body: {json.dumps(expected_body, ensure_ascii=False, sort_keys=True)}")
            print(f"  actual body:   {json.dumps(body, ensure_ascii=False, sort_keys=True)}")
        else:
            passed += 1
            print(f"PASS seq={seq} type={delivery['event']['type']} status={status}")
    total = len(fixture["deliveries"])
    print(f"\nNight {fixture['night']}: {passed}/{total} deliveries matched the fixture")
    if failures:
        print(f"{failures} mismatch(es) found")
    return 0 if failures == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Replay Night 0 and diff the responses.")
    parser.add_argument(
        "--in-process",
        action="store_true",
        help="drive the ASGI app directly instead of using a running server",
    )
    parser.add_argument("--url", default=BASE, help="base URL of a running server")
    args = parser.parse_args()

    with FIXTURE.open(encoding="utf-8") as handle:
        fixture = json.load(handle)

    session_id = "NIGHT0-REPLAY-" + uuid.uuid4().hex[:12]
    if args.in_process:
        results = asyncio.run(replay_in_process(fixture, session_id))
    else:
        results = replay_http(fixture, args.url, session_id)
    return report(fixture, results)


if __name__ == "__main__":
    sys.path.insert(0, str(REPO_ROOT))
    raise SystemExit(main())
