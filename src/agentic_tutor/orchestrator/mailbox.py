"""Unbounded FIFO mailbox for one actor (message bus, building block 1).

A :class:`Mailbox` is a queue of :class:`~agentic_tutor.acl.ACLMessage` objects
owned by a single actor. Sending never blocks and never awaits (the queue is
unbounded), so any code running on the event loop can ``send()`` at any time.
The owner waits with ``await mailbox.receive()`` inside its own task; that wait
is cancellable like any ``await``, and :meth:`Mailbox.close` wakes it up.
"""

from __future__ import annotations

import asyncio

from agentic_tutor.acl import ACLMessage


class MailboxClosedError(RuntimeError):
    """Raised by :meth:`Mailbox.receive` once a closed mailbox has no messages
    left, and by :meth:`Mailbox.send` on a closed mailbox."""


class _Closed:
    """Marker enqueued by :meth:`Mailbox.close` to wake a waiting receiver."""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "<closed>"


_CLOSED = _Closed()


class Mailbox:
    """Unbounded FIFO queue of ACL messages.

    Closing is cooperative: messages already queued can still be received (so
    the owner can finish what it holds), but nothing new is accepted.
    """

    def __init__(self) -> None:
        self._queue: asyncio.Queue[ACLMessage | _Closed] = asyncio.Queue()
        self._closed = False

    @property
    def closed(self) -> bool:
        """True after :meth:`close`; the mailbox then rejects new messages."""
        return self._closed

    @property
    def size(self) -> int:
        """Number of messages waiting to be received."""
        return self._queue.qsize() - (1 if self._closed else 0)

    def send(self, msg: ACLMessage) -> None:
        """Enqueue ``msg`` without blocking.

        Raises:
            MailboxClosedError: if the mailbox is closed.
        """
        if self._closed:
            raise MailboxClosedError("mailbox is closed")
        self._queue.put_nowait(msg)

    async def receive(self) -> ACLMessage:
        """Await the next message in FIFO order.

        Once a closed mailbox has delivered everything it held, this raises
        :class:`MailboxClosedError`; that is how an owner learns it should stop.
        Cancelling the awaiting task interrupts the wait without consuming a
        message, so the next ``receive()`` still returns it.
        """
        item = await self._queue.get()
        if isinstance(item, _Closed):
            # Keep the marker so that every later receive() fails immediately.
            self._queue.put_nowait(item)
            raise MailboxClosedError("mailbox is closed")
        return item

    def close(self) -> None:
        """Stop accepting new messages. Idempotent; queued messages stay readable."""
        if self._closed:
            return
        self._closed = True
        self._queue.put_nowait(_CLOSED)

    def drain(self) -> list[ACLMessage]:
        """Remove and return every queued message, oldest first.

        Used when an actor is replaced or stopped so that its undelivered mail
        is replayed or dead-lettered instead of being lost.
        """
        messages: list[ACLMessage] = []
        while not self._queue.empty():
            item = self._queue.get_nowait()
            if not isinstance(item, _Closed):
                messages.append(item)
        if self._closed:
            self._queue.put_nowait(_CLOSED)
        return messages

    def __repr__(self) -> str:
        return f"Mailbox(size={self.size}, closed={self._closed})"
