"""The mailbox: unbounded FIFO delivery, cooperative close, cancellable receive."""

from __future__ import annotations

import asyncio

import pytest
from orchestrator_support import msg

from agentic_tutor.orchestrator.mailbox import Mailbox, MailboxClosedError

pytestmark = pytest.mark.asyncio


async def test_messages_are_received_in_fifo_order():
    mailbox = Mailbox()
    for index in range(5):
        mailbox.send(msg("a", content={"index": index}))

    received = [await mailbox.receive() for _ in range(5)]
    assert [m.content["index"] for m in received] == [0, 1, 2, 3, 4]
    assert mailbox.size == 0


async def test_send_never_blocks_or_awaits():
    mailbox = Mailbox()
    for index in range(10_000):  # no receiver is running: still no blocking
        mailbox.send(msg("a", content={"index": index}))

    assert mailbox.size == 10_000
    assert not mailbox.closed


async def test_close_then_send_raises_a_clear_error():
    mailbox = Mailbox()
    mailbox.close()

    with pytest.raises(MailboxClosedError, match="closed"):
        mailbox.send(msg("a"))
    assert mailbox.closed


async def test_closed_mailbox_is_drained_before_receive_fails():
    mailbox = Mailbox()
    mailbox.send(msg("a", content={"index": 1}))
    mailbox.send(msg("a", content={"index": 2}))
    mailbox.close()

    first, second = await mailbox.receive(), await mailbox.receive()
    assert (first.content["index"], second.content["index"]) == (1, 2)
    with pytest.raises(MailboxClosedError):
        await mailbox.receive()
    with pytest.raises(MailboxClosedError):  # stays closed
        await mailbox.receive()
    assert mailbox.size == 0


async def test_close_is_idempotent_and_wakes_a_waiting_receiver():
    mailbox = Mailbox()
    waiting = asyncio.create_task(mailbox.receive())
    await asyncio.sleep(0)
    assert not waiting.done()

    mailbox.close()
    mailbox.close()
    with pytest.raises(MailboxClosedError):
        await asyncio.wait_for(waiting, timeout=1.0)


async def test_cancelling_a_receive_does_not_lose_the_message():
    mailbox = Mailbox()
    waiting = asyncio.create_task(mailbox.receive())
    await asyncio.sleep(0)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting

    mailbox.send(msg("a", content={"index": 7}))
    assert (await mailbox.receive()).content == {"index": 7}


async def test_message_sent_while_receive_is_cancelled_is_still_delivered():
    mailbox = Mailbox()
    waiting = asyncio.create_task(mailbox.receive())
    await asyncio.sleep(0)
    mailbox.send(msg("a", content={"index": 1}))  # wakes the receiver ...
    waiting.cancel()  # ... which is cancelled before it resumes
    with pytest.raises(asyncio.CancelledError):
        await waiting

    assert (await mailbox.receive()).content == {"index": 1}


async def test_drain_removes_and_returns_queued_messages():
    mailbox = Mailbox()
    mailbox.send(msg("a", content={"index": 1}))
    mailbox.send(msg("a", content={"index": 2}))
    mailbox.close()

    drained = mailbox.drain()
    assert [m.content["index"] for m in drained] == [1, 2]
    assert mailbox.size == 0
    assert mailbox.drain() == []
    with pytest.raises(MailboxClosedError):  # the close marker survived the drain
        await mailbox.receive()


async def test_repr_mentions_size_and_state():
    mailbox = Mailbox()
    mailbox.send(msg("a"))
    assert repr(mailbox) == "Mailbox(size=1, closed=False)"
