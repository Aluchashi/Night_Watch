"""Per-session ordering for the Night Watch API.

Each session delivers events with a strictly increasing ``seq``.  The wire
may reorder arrivals, so a session keeps one ordered stream:

* ``next_seq`` is the sequence number the session is waiting for.
* ``seq -> Future`` maps every accepted sequence number to the future that
  carries its response, so a caller can await its own event.
* A *gap* is a missing sequence number.  The session waits
  ``gap_timeout_ms`` for it before skipping ahead to the lowest buffered
  sequence number.  The gap window is measured from the moment the missing
  sequence is first observed; unrelated arrivals never extend it.
* A skipped sequence number that turns up later is *stale*: it is answered
  with ``409 STALE_SEQ`` because its slot was already given to a later event.

Duplicate handling:

* The same sequence number with a byte-identical payload replays the stored
  response verbatim.
* The same sequence number with a different payload is a conflict and is
  answered with ``409 PAYLOAD_MISMATCH``.

Nothing in this module touches ledger or rule state; it only decides *when*
an event may be processed and *what* it is answered with.
"""

from __future__ import annotations

import asyncio
import copy
import json
from dataclasses import dataclass, field

__all__ = ["OrderedStream", "canonical_payload", "DEFAULT_GAP_TIMEOUT_MS"]

#: Fallback gap window used when a session config does not provide one.
DEFAULT_GAP_TIMEOUT_MS = 1500

#: Upper bound on how long a caller waits for its event to be processed.
PROCESS_TIMEOUT_S = 7.8


def canonical_payload(event: dict) -> str:
    """Stable serialization used to compare two deliveries of one ``seq``."""
    return json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass
class OrderedStream:
    """Ordering state for a single session."""

    gap_ms: int = DEFAULT_GAP_TIMEOUT_MS
    next_seq: int = 1
    #: seq -> (status, body) of every processed event, for duplicate replay.
    responses: dict[int, tuple[int, dict]] = field(default_factory=dict)
    #: seq -> canonical payload of every processed event.
    payloads: dict[int, str] = field(default_factory=dict)
    #: seq -> (event, future) of every event that is buffered but not processed.
    pending: dict[int, tuple[dict, asyncio.Future]] = field(default_factory=dict)
    #: Sequence numbers that were skipped by a gap and must never be processed.
    skipped: set[int] = field(default_factory=set)

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)
    worker: asyncio.Task | None = None
    _gap_deadline: float | None = None

    # -- state helpers ---------------------------------------------------

    def remember(self, seq: int, status: int, body: dict, payload: str) -> None:
        """Record a processed event so a duplicate can replay it."""
        self.responses[seq] = (status, copy.deepcopy(body))
        self.payloads[seq] = payload

    def is_duplicate(self, seq: int, payload: str) -> tuple[bool, tuple[int, dict] | None]:
        """Return ``(is_duplicate, stored_response)`` for an already seen seq."""
        if seq not in self.responses:
            return False, None
        return self.payloads[seq] == payload, self.responses[seq]

    def is_stale(self, seq: int) -> bool:
        """True when ``seq`` was already passed over by a gap."""
        return seq in self.skipped or seq < self.next_seq

    # -- intake ----------------------------------------------------------

    async def submit(self, event: dict, process) -> tuple[int, dict]:
        """Accept one delivery and return ``(status, body)``.

        ``process`` is the callable that turns an event into
        ``(status, body)``.  It is only ever called for events that arrive in
        order.
        """
        seq = event["seq"]
        payload = canonical_payload(event)

        if seq in self.responses:
            same, stored = self.is_duplicate(seq, payload)
            if same and stored is not None:
                # A repeated delivery replays the previous answer verbatim.
                return stored
            return 409, {"error": "PAYLOAD_MISMATCH"}

        if self.is_stale(seq):
            # The slot was given to a later event while this one was missing.
            return 409, {"error": "STALE_SEQ"}

        if seq in self.pending:
            old, future = self.pending[seq]
            if canonical_payload(old) == payload:
                return await asyncio.shield(future)
            return 409, {"error": "PAYLOAD_MISMATCH"}

        future = asyncio.get_running_loop().create_future()
        self.pending[seq] = (copy.deepcopy(event), future)
        async with self.condition:
            self.condition.notify_all()
        if self.worker is None or self.worker.done():
            self.worker = asyncio.create_task(self._run(process))
        try:
            return await asyncio.wait_for(asyncio.shield(future), timeout=PROCESS_TIMEOUT_S)
        except asyncio.TimeoutError:
            return 503, {"error": "PROCESSING_TIMEOUT"}

    # -- worker ----------------------------------------------------------

    async def _run(self, process) -> None:
        while self.pending:
            async with self.lock:
                if self.next_seq in self.pending:
                    event, future = self.pending.pop(self.next_seq)
                    try:
                        status, body = process(event)
                    except Exception:
                        status, body = 500, {"error": "INTERNAL_ERROR"}
                    self.remember(event["seq"], status, body, canonical_payload(event))
                    self.next_seq = event["seq"] + 1
                    self._gap_deadline = None
                    if not future.done():
                        future.set_result((status, body))
                    continue

                if self._gap_deadline is None:
                    # The gap window starts now and is not extended by
                    # arrivals for other sequence numbers.
                    self._gap_deadline = asyncio.get_running_loop().time() + self.gap_ms / 1000
                wait = max(0.0, self._gap_deadline - asyncio.get_running_loop().time())

            try:
                async with self.condition:
                    await asyncio.wait_for(self.condition.wait(), timeout=wait)
            except asyncio.TimeoutError:
                async with self.lock:
                    if self.pending and self.next_seq not in self.pending:
                        lowest = min(self.pending)
                        # Everything between next_seq and the lowest buffered
                        # sequence number is lost for good.
                        self.skipped.update(range(self.next_seq, lowest))
                        self.next_seq = lowest
                    self._gap_deadline = None
