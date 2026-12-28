"""Message router: agent names to mailboxes, message log, dead letters (building block 2).

The router is the message bus. Every message goes through
:meth:`MessageRouter.send`, which looks up the receiver's mailbox by agent
name. Nothing is ever dropped silently: a message that cannot be delivered is
kept as a :class:`DeadLetter` with a reason, and the caller only gets ``False``
back (no exception escapes into the sender's call stack).

Every routed message is also appended to a :class:`MessageLog` with a sequence
number and a timestamp, so a whole session can be checked afterwards against
the collaboration diagram.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from agentic_tutor.acl import ACLMessage
from agentic_tutor.orchestrator.mailbox import Mailbox, MailboxClosedError


class DeadLetterReason(StrEnum):
    """Why a message was not (or not fully) processed by its receiver."""

    UNKNOWN_RECEIVER = "unknown-receiver"  # no agent registered under this name
    RECEIVER_CLOSED = "receiver-closed"  # the agent's mailbox is closed
    ACTOR_FAILED = "actor-failed"  # processing this message raised in the actor
    ACTOR_CANCELLED = "actor-cancelled"  # the actor was cancelled mid-message
    ACTOR_STOPPED = "actor-stopped"  # the actor stopped before reaching this message
    UNHANDLED = "unhandled"  # the actor has no handler for this protocol


@dataclass(frozen=True)
class DeadLetter:
    """A message that did not reach (or did not survive) its receiver."""

    message: ACLMessage
    reason: DeadLetterReason
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "reason": self.reason.value,
            "timestamp": _iso(self.timestamp),
            "message": self.message.model_dump(mode="json"),
        }


@dataclass(frozen=True)
class MessageRecord:
    """One routed message in the :class:`MessageLog`."""

    seq: int
    timestamp: float
    message: ACLMessage
    delivered: bool
    """True if the message was put in the receiver's mailbox, False if dead-lettered."""
    reason: DeadLetterReason | None = None
    """Set when the message was dead-lettered at routing time."""

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "timestamp": _iso(self.timestamp),
            "delivered": self.delivered,
            "reason": self.reason.value if self.reason else None,
            "message": self.message.model_dump(mode="json"),
        }


class MessageLog:
    """Ordered, append-only log of routed messages.

    The log itself is safe to write from any thread: :meth:`add` assigns the
    sequence number and appends under one lock. (The router and the mailboxes
    are not; use them from the event loop's thread.) Inside asyncio nothing
    awaits during an append, so iteration in a callback never sees a
    half-written record.
    """

    def __init__(self) -> None:
        self._records: list[MessageRecord] = []
        self._count = 0  # not the length of the list: see forget()
        self._lock = threading.Lock()

    def add(
        self, message: ACLMessage, *, delivered: bool, reason: DeadLetterReason | None = None
    ) -> MessageRecord:
        """Log ``message`` as the next record, numbered 1, 2, ... in append order."""
        with self._lock:
            self._count += 1
            record = MessageRecord(
                seq=self._count,
                timestamp=time.time(),
                message=message,
                delivered=delivered,
                reason=reason,
            )
            self._records.append(record)
        return record

    def append(self, record: MessageRecord) -> None:
        """Append a ready-made record (its ``seq`` is kept as given)."""
        with self._lock:
            self._count = max(self._count, record.seq)
            self._records.append(record)

    def forget(self, names: Collection[str]) -> None:
        """Drop the messages from and to these agents."""
        with self._lock:
            self._records = [r for r in self._records if not _concerns(r.message, names)]

    def __iter__(self) -> Iterator[MessageRecord]:
        return iter(self._records)

    def __len__(self) -> int:
        return len(self._records)

    def records(self) -> list[MessageRecord]:
        """Snapshot of the log as a list (safe to keep while messages keep flowing)."""
        with self._lock:
            return list(self._records)

    def export(self) -> list[dict[str, Any]]:
        """The whole log as plain dictionaries (JSON-ready)."""
        return [record.to_dict() for record in self.records()]


class ActorRef:
    """Address of another agent by name, for sending without a mailbox reference."""

    __slots__ = ("_router", "name")

    def __init__(self, router: MessageRouter, name: str) -> None:
        self._router = router
        self.name = name

    def send(self, msg: ACLMessage) -> bool:
        """Route ``msg`` to this agent (its ``receiver`` is overwritten with the name).

        Returns True if the message was delivered, False if it was dead-lettered.
        """
        if msg.receiver != self.name:
            msg = msg.model_copy(update={"receiver": self.name})
        return self._router.send(msg)

    def __repr__(self) -> str:
        return f"ActorRef({self.name!r})"


Observer = Callable[[MessageRecord], None]
"""Signature of a tracing callback passed to :meth:`MessageRouter.subscribe`."""

_logger = logging.getLogger(__name__)


class MessageRouter:
    """Maps agent names to mailboxes and routes :class:`ACLMessage` objects."""

    def __init__(self) -> None:
        self._mailboxes: dict[str, Mailbox] = {}
        self._log = MessageLog()
        self._dead_letters: list[DeadLetter] = []
        self._observers: list[Observer] = []

    @property
    def message_log(self) -> MessageLog:
        """Every routed message, in routing order."""
        return self._log

    @property
    def dead_letters(self) -> list[DeadLetter]:
        """Messages that could not be processed, oldest first."""
        return self._dead_letters

    @property
    def names(self) -> list[str]:
        """Registered agent names, in registration order."""
        return list(self._mailboxes)

    def register(self, name: str, mailbox: Mailbox) -> None:
        """Bind ``name`` to ``mailbox``.

        Raises:
            ValueError: if ``name`` is already bound to an open mailbox.
        """
        current = self._mailboxes.get(name)
        if current is not None and not current.closed:
            raise ValueError(f"agent {name!r} is already registered")
        self._mailboxes[name] = mailbox

    def unregister(self, name: str) -> Mailbox | None:
        """Remove the binding for ``name``; returns the mailbox, or None if unbound."""
        return self._mailboxes.pop(name, None)

    def lookup(self, name: str) -> Mailbox | None:
        """The mailbox bound to ``name``, or None."""
        return self._mailboxes.get(name)

    def ref(self, name: str) -> ActorRef:
        """A sending helper for the agent called ``name``."""
        return ActorRef(self, name)

    def send(self, msg: ACLMessage) -> bool:
        """Deliver ``msg`` to its receiver's mailbox and log it.

        The call never raises: if the receiver is unknown or its mailbox is
        closed the message is dead-lettered and False is returned. True means
        the message is queued in the receiver's mailbox.
        """
        reason: DeadLetterReason | None = None
        mailbox = self._mailboxes.get(msg.receiver)
        if mailbox is None:
            reason = DeadLetterReason.UNKNOWN_RECEIVER
        else:
            try:
                mailbox.send(msg)
            except MailboxClosedError:
                reason = DeadLetterReason.RECEIVER_CLOSED
        record = self._log.add(msg, delivered=reason is None, reason=reason)
        if reason is not None:
            self._dead_letters.append(DeadLetter(msg, reason, record.timestamp))
        self._notify(record)
        return reason is None

    def broadcast(
        self, msg_factory: Callable[[str], ACLMessage], *, exclude: Iterable[str] = ()
    ) -> list[str]:
        """Send one message to every registered agent not named in ``exclude``.

        ``msg_factory(name)`` builds the message for agent ``name`` (so the
        receiver can be set per agent). Returns the names that were sent to,
        in registration order. Needed for the ZamknięcieSesji broadcast, which
        skips the sender and the Reviewer (one per subject, shared by sessions).
        """
        skipped = set(exclude)
        return [
            name for name in self.names if name not in skipped and self.send(msg_factory(name))
        ]

    def dead_letter(self, msg: ACLMessage, reason: DeadLetterReason) -> DeadLetter:
        """Record a message its receiver could not process (already logged when routed).

        Used by actors, e.g. for a message that crashed a handler.
        """
        letter = DeadLetter(msg, reason)
        self._dead_letters.append(letter)
        return letter

    def forget(self, names: Collection[str]) -> None:
        """Drop everything kept about agents that are gone. A server runs for weeks, and the
        messages of a session hold all its course materials."""
        self._log.forget(names)
        self._dead_letters[:] = [x for x in self._dead_letters if not _concerns(x.message, names)]

    def subscribe(self, observer: Observer) -> Callable[[], None]:
        """Get ``observer(record)`` called for every routed message, for live tracing.

        Returns a function that removes the observer. An observer that raises
        cannot break routing; the error is logged instead.
        """
        self._observers.append(observer)

        def unsubscribe() -> None:
            if observer in self._observers:
                self._observers.remove(observer)

        return unsubscribe

    def _notify(self, record: MessageRecord) -> None:
        for observer in tuple(self._observers):
            try:
                observer(record)
            except Exception:
                _logger.exception("message observer %r failed", observer)


def _concerns(msg: ACLMessage, names: Collection[str]) -> bool:
    return msg.sender in names or msg.receiver in names


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).isoformat()
