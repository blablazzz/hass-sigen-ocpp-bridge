"""Persisted, ordered queue of OCPP transaction messages.

Messages refer to their session by a local reference until CircleLink returns
the real transactionId in the StartTransaction reply.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any
import uuid

START = "StartTransaction"
METER = "MeterValues"
STOP = "StopTransaction"

DEFAULT_MAX_ATTEMPTS = 5
SET_ASIDE_KEEP = 100


@dataclass(slots=True)
class QueuedMessage:
    id: str  # reused as the OCPP message id on every retry
    action: str
    payload: dict[str, Any]
    session_ref: str
    attempts: int = 0


class Outbox:
    def __init__(self, data: dict[str, Any] | None = None, *, max_attempts: int = DEFAULT_MAX_ATTEMPTS) -> None:
        data = data or {}
        self._max_attempts = max_attempts
        self._queue = [QueuedMessage(**m) for m in data.get("queue", [])]
        self.set_aside = [QueuedMessage(**m) for m in data.get("set_aside", [])]
        self._tx_ids: dict[str, int] = dict(data.get("tx_ids", {}))
        # Sessions whose StartTransaction was set aside: their later messages
        # cannot be delivered either.
        self._dead: set[str] = set(data.get("dead_refs", []))

    def __len__(self) -> int:
        return len(self._queue)

    def to_dict(self) -> dict[str, Any]:
        return {
            "queue": [asdict(m) for m in self._queue],
            "set_aside": [asdict(m) for m in self.set_aside],
            "tx_ids": dict(self._tx_ids),
            "dead_refs": sorted(self._dead),
        }

    def put(self, action: str, payload: dict[str, Any], session_ref: str) -> QueuedMessage | None:
        """Queue a message; None if it was dropped (MeterValues of a dead session)."""
        message = QueuedMessage(str(uuid.uuid4()), action, payload, session_ref)
        if session_ref in self._dead:
            if action == METER:
                return None
            if action == STOP:
                self._dead.discard(session_ref)
            self._keep_aside([message])
            return message
        self._queue.append(message)
        return message

    def peek(self) -> QueuedMessage | None:
        return self._queue[0] if self._queue else None

    def resolve(self, message: QueuedMessage) -> dict[str, Any] | None:
        """The payload to send, or None if its session never got a transactionId."""
        payload = dict(message.payload)
        if message.action == START:
            return payload
        transaction_id = self._tx_ids.get(message.session_ref)
        if transaction_id is None:
            return None
        payload["transaction_id"] = transaction_id
        return payload

    def transaction_id(self, session_ref: str) -> int | None:
        return self._tx_ids.get(session_ref)

    def thin_meter_values(self, keep: int) -> None:
        """After a long outage keep only the newest MeterValues; Start and Stop always stay."""
        meters = [m for m in self._queue[1:] if m.action == METER]  # never the one in flight
        for message in meters[: max(0, len(meters) - keep)]:
            self._queue.remove(message)

    def ack(self, message: QueuedMessage, transaction_id: int | None = None) -> None:
        if message not in self._queue:
            return  # discarded while it was being sent
        self._queue.remove(message)
        if message.action == START and transaction_id is not None:
            self._tx_ids[message.session_ref] = transaction_id
        elif message.action == STOP:
            self._tx_ids.pop(message.session_ref, None)

    def fail(self, message: QueuedMessage) -> bool:
        """Count a failed attempt; True if the message was set aside."""
        if message not in self._queue:
            return False
        message.attempts += 1
        if message.attempts < self._max_attempts:
            return False
        if message.action == START:
            self.set_aside_session(message.session_ref)
        else:
            self._queue.remove(message)
            self._keep_aside([message])
        return True

    def set_aside_session(self, session_ref: str) -> None:
        """Take a session out of the queue: it has no transactionId to send with."""
        self._dead.add(session_ref)
        messages = [m for m in self._queue if m.session_ref == session_ref]
        for message in messages:
            self._queue.remove(message)
        self._keep_aside(messages)
        if any(m.action == STOP for m in messages):
            self._dead.discard(session_ref)

    def discard_all(self) -> None:
        self._queue.clear()
        self.set_aside.clear()
        self._tx_ids.clear()
        self._dead.clear()

    def _keep_aside(self, messages: list[QueuedMessage]) -> None:
        """Keep Start and Stop, which carry the session's data; MeterValues are dropped."""
        kept = [m for m in messages if m.action != METER]
        self.set_aside = (self.set_aside + kept)[-SET_ASIDE_KEEP:]
