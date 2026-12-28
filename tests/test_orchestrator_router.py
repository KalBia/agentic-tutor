"""The message router: delivery by name, dead letters, message log, observers."""

from __future__ import annotations

import threading

import pytest
from orchestrator_support import msg

from agentic_tutor.acl import GaiaProtocol
from agentic_tutor.orchestrator.mailbox import Mailbox
from agentic_tutor.orchestrator.router import (
    DeadLetterReason,
    MessageRecord,
    MessageRouter,
)

pytestmark = pytest.mark.asyncio


async def test_send_delivers_to_the_mailbox_registered_under_the_receiver_name():
    router = MessageRouter()
    router.register("Nadzorca-s1", mailbox := Mailbox())

    assert router.send(msg("Nadzorca-s1", content={"step": 1})) is True

    delivered = await mailbox.receive()
    assert delivered.content == {"step": 1}
    assert router.names == ["Nadzorca-s1"]
    assert router.lookup("Nadzorca-s1") is mailbox


async def test_register_rejects_a_second_open_mailbox_for_the_same_name():
    router = MessageRouter()
    router.register("Tutor-s1", Mailbox())

    with pytest.raises(ValueError, match="already registered"):
        router.register("Tutor-s1", Mailbox())

    router.unregister("Tutor-s1")
    router.register("Tutor-s1", Mailbox())  # the name is free again
    assert router.names == ["Tutor-s1"]
    assert router.unregister("nobody") is None


async def test_message_to_unknown_receiver_is_dead_lettered_not_raised():
    router = MessageRouter()

    message = msg("Ghost")
    assert router.send(message) is False

    assert [(d.message, d.reason) for d in router.dead_letters] == [
        (message, DeadLetterReason.UNKNOWN_RECEIVER)
    ]


async def test_message_to_closed_mailbox_is_dead_lettered():
    router = MessageRouter()
    mailbox = Mailbox()
    router.register("Tutor-s1", mailbox)
    mailbox.close()

    message = msg("Tutor-s1")
    assert router.send(message) is False

    assert router.dead_letters[0].reason is DeadLetterReason.RECEIVER_CLOSED
    assert mailbox.size == 0


async def test_log_records_every_routed_message_with_sequence_numbers_and_timestamps():
    router = MessageRouter()
    router.register("a", Mailbox())
    router.register("b", Mailbox())
    first = msg("a", content={"index": 1})
    lost = msg("nobody")
    second = msg("b", sender="a", content={"index": 2})

    for message in (first, lost, second):
        router.send(message)

    log = router.message_log
    assert len(log) == 3
    assert [record.seq for record in log] == [1, 2, 3]
    assert [record.message for record in log] == [first, lost, second]
    timestamps = [record.timestamp for record in log]
    assert timestamps == sorted(timestamps) and all(t > 0 for t in timestamps)
    assert [(r.delivered, r.reason) for r in log] == [
        (True, None),
        (False, DeadLetterReason.UNKNOWN_RECEIVER),
        (True, None),
    ]


async def test_log_export_is_a_list_of_plain_records():
    router = MessageRouter()
    router.register("a", Mailbox())
    router.send(
        msg("a", sender="Tutor-s1", gaia_protocol=GaiaProtocol.PYTANIE, content={"q": 1})
    )

    (record,) = router.message_log.export()
    assert record["seq"] == 1
    assert record["delivered"] is True
    assert record["reason"] is None
    assert record["timestamp"].endswith("+00:00")
    assert record["message"]["sender"] == "Tutor-s1"
    assert record["message"]["receiver"] == "a"
    assert record["message"]["gaia_protocol"] == "Pytanie"
    assert record["message"]["content"] == {"q": 1}
    assert record["message"]["performative"] == "query-ref"


async def test_log_records_is_a_snapshot_and_the_log_is_iterable():
    router = MessageRouter()
    router.register("a", Mailbox())
    router.send(msg("a"))
    snapshot = router.message_log.records()

    router.send(msg("a"))

    assert len(snapshot) == 1
    assert len(list(router.message_log)) == 2
    assert router.message_log.records()[-1].seq == 2


async def test_log_can_be_appended_to_from_several_threads():
    log = MessageRouter().message_log

    def append_many() -> None:
        for _ in range(500):
            log.append(MessageRecord(0, 0.0, msg("a"), True))

    threads = [threading.Thread(target=append_many) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(log) == 2000


async def test_sequence_numbers_stay_unique_when_several_threads_log():
    log = MessageRouter().message_log

    def add_many() -> None:
        for _ in range(500):
            log.add(msg("a"), delivered=True)

    threads = [threading.Thread(target=add_many) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert [record.seq for record in log] == list(range(1, 2001))


async def test_broadcast_sends_one_message_per_registered_agent():
    router = MessageRouter()
    for name in ("Nadzorca-s1", "Tutor-s1", "Researcher-s1"):
        router.register(name, Mailbox())

    sent = router.broadcast(
        lambda name: msg(name, sender="Nadzorca-s1", gaia_protocol=GaiaProtocol.ZAMKNIECIE_SESJI)
    )

    assert sent == ["Nadzorca-s1", "Tutor-s1", "Researcher-s1"]
    for name in sent:
        received = await router.lookup(name).receive()  # type: ignore[union-attr]
        assert received.receiver == name
    assert len(router.message_log) == 3


async def test_broadcast_without_agents_sends_nothing():
    router = MessageRouter()

    assert router.broadcast(lambda name: msg(name)) == []
    assert len(router.message_log) == 0


async def test_observer_sees_every_routed_message_until_unsubscribed():
    router = MessageRouter()
    router.register("a", Mailbox())
    seen: list[str] = []
    unsubscribe = router.subscribe(lambda record: seen.append(record.message.receiver))

    router.send(msg("a"))
    unsubscribe()
    router.send(msg("a"))

    assert seen == ["a"]
    unsubscribe()  # unsubscribing twice is harmless


async def test_failing_observer_does_not_break_the_sender():
    router = MessageRouter()
    mailbox = Mailbox()
    router.register("a", mailbox)

    def broken(record: object) -> None:
        raise RuntimeError("tracer bug")

    router.subscribe(broken)
    assert router.send(msg("a")) is True
    assert mailbox.size == 1
    assert len(router.message_log) == 1


async def test_actor_ref_overwrites_the_receiver():
    router = MessageRouter()
    mailbox = Mailbox()
    router.register("Tutor-s1", mailbox)

    assert router.ref("Tutor-s1").send(msg("someone-else")) is True
    assert (await mailbox.receive()).receiver == "Tutor-s1"
    assert repr(router.ref("Tutor-s1")) == "ActorRef('Tutor-s1')"


async def test_dead_letter_entry_can_be_exported():
    router = MessageRouter()
    router.send(msg("Ghost", content={"x": 1}))

    (letter,) = router.dead_letters
    exported = letter.to_dict()
    assert exported["reason"] == "unknown-receiver"
    assert exported["message"]["receiver"] == "Ghost"
    assert exported["message"]["content"] == {"x": 1}


async def test_forgotten_agents_leave_no_messages_and_numbers_go_on():
    router = MessageRouter()
    router.register("Tutor-s2", Mailbox())
    for receiver in ("Tutor-s1", "Tutor-s2", "Tutor-s1"):
        router.send(msg(receiver))
    router.forget({"Tutor-s1"})
    router.send(msg("Tutor-s2"))
    assert [(r.seq, r.message.receiver) for r in router.message_log] == [(2, "Tutor-s2"), (4, "Tutor-s2")]
    assert router.dead_letters == []
