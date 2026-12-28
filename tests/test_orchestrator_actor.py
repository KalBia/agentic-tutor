"""The actor base class: dispatch by Gaia protocol, ask/reply correlation, failures."""

from __future__ import annotations

import asyncio

import pytest
from orchestrator_support import assert_no_leaked_tasks, msg, reply_to, wait_until

from agentic_tutor.acl import ACLMessage, Performative
from agentic_tutor.acl import GaiaProtocol as G
from agentic_tutor.orchestrator.actor import (
    Actor,
    ActorFailure,
    ActorStoppedError,
    AskTimeoutError,
    AskUndeliverableError,
    handler_name,
)
from agentic_tutor.orchestrator.router import DeadLetterReason, MessageRouter


class Recorder(Actor):
    """Records what it was told, through protocol handlers or the fallback."""

    def __init__(self, name: str, router: MessageRouter) -> None:
        super().__init__(name, router)
        self.seen: list[tuple[str, dict]] = []

    async def on_pytanie(self, message: ACLMessage) -> None:
        self.seen.append(("pytanie", message.content))

    async def on_odpowiedz(self, message: ACLMessage) -> None:
        self.seen.append(("odpowiedz", message.content))

    async def on_krok_nauki(self, message: ACLMessage) -> None:
        self.seen.append(("krok_nauki", message.content))

    async def handle(self, message: ACLMessage) -> None:
        self.seen.append(("handle", message.content))


class Asker(Recorder):
    """Asks the tutor a question and records the reply or the timeout."""

    def __init__(self, name: str, router: MessageRouter, timeout: float = 2.0) -> None:
        super().__init__(name, router)
        self.timeout = timeout
        self.results: list[object] = []
        self.requests: list[ACLMessage] = []

    async def on_start_sesji(self, message: ACLMessage) -> None:
        request = msg("Tutor-s1", sender=self.name, reply_with=message.content.get("id"))
        self.requests.append(request)
        try:
            reply = await self.ask(request, timeout=self.timeout)
            self.results.append(reply.content)
        except AskTimeoutError:
            self.results.append("timeout")


class Tutor(Actor):
    """Answers a question, after sending one unrelated message first."""

    async def on_pytanie(self, message: ACLMessage) -> None:
        noise = msg(message.sender, sender=self.name, gaia_protocol=G.KROK_NAUKI)
        noise.reply_with = "noise"
        self.ref(message.sender).send(noise)
        self.ref(message.sender).send(reply_to(message, {"answer": 42}))


class PoliteTutor(Actor):
    """Answers with agree first and the result second, both replies to the request."""

    async def on_pytanie(self, message: ACLMessage) -> None:
        self.ref(message.sender).send(message.reply(Performative.AGREE))
        self.ref(message.sender).send(reply_to(message, {"answer": 42}))


class PatientAsker(Recorder):
    """Asks and waits for the result act only, not for the agree before it."""

    def __init__(self, name: str, router: MessageRouter) -> None:
        super().__init__(name, router)
        self.results: list[object] = []

    async def on_start_sesji(self, message: ACLMessage) -> None:
        request = msg("Tutor-s1", sender=self.name, reply_with="r1")
        accept = lambda reply: reply.performative is Performative.INFORM
        self.results.append((await self.ask(request, accept=accept)).content)


class Crasher(Actor):
    def __init__(self, name: str, router: MessageRouter) -> None:
        super().__init__(name, router)
        self.shutdown_calls = 0

    async def on_pytanie(self, message: ACLMessage) -> None:
        raise ValueError("bad question")

    def shutdown(self) -> None:
        self.shutdown_calls += 1


class StartupCrasher(Actor):
    async def startup(self) -> None:
        raise RuntimeError("no database")


class Slow(Actor):
    def __init__(self, name: str, router: MessageRouter) -> None:
        super().__init__(name, router)
        self.done: list[str] = []
        self.started: list[str] = []

    async def on_pytanie(self, message: ACLMessage) -> None:
        self.started.append(message.content["id"])
        await asyncio.sleep(0.05)
        self.done.append(message.content["id"])


async def run_actors(*actors: Actor) -> list[asyncio.Task[None]]:
    """Start actors without a supervisor: register them and run each in a task."""
    for actor in actors:
        actor.router.register(actor.name, actor.mailbox)
    return [asyncio.create_task(actor.run()) for actor in actors]


async def stop_actors(actors: list[Actor], tasks: list[asyncio.Task[None]]) -> None:
    for actor in actors:
        actor.request_stop()
    await asyncio.gather(*tasks)


@pytest.mark.parametrize(
    ("protocol", "expected"),
    [
        (G.PRZEKAZANIE_MATERIALOW, "on_przekazanie_materialow"),
        (G.ZGLOSZENIE_NIESPOJNOSCI, "on_zgloszenie_niespojnosci"),
        (G.ZAMKNIECIE_SESJI, "on_zamkniecie_sesji"),
        (G.ZLECENIE_UZUPELNIENIA_BAZY, "on_zlecenie_uzupelnienia_bazy"),
        (G.PYTANIE, "on_pytanie"),
        (G.PROSBA_O_MATERIALY, "on_prosba_o_materialy"),  # a run of capitals: "OM"
        ("PrzekazanieMateriałów", "on_przekazanie_materialow"),
    ],
)
def test_handler_name_is_the_snake_cased_gaia_protocol(protocol, expected):
    assert handler_name(protocol) == expected


def test_every_gaia_protocol_gets_a_unique_ascii_handler_name():
    names = [handler_name(protocol) for protocol in G]
    assert len(set(names)) == len(names)
    assert all(name.isascii() and name.replace("_", "").isalnum() for name in names)


@pytest.mark.asyncio
async def test_messages_are_dispatched_to_the_handler_of_their_gaia_protocol():
    router = MessageRouter()
    recorder = Recorder("Tutor-s1", router)
    tasks = await run_actors(recorder)
    try:
        router.send(msg("Tutor-s1", gaia_protocol=G.PYTANIE, content={"q": 1}))
        router.send(msg("Tutor-s1", gaia_protocol=G.KROK_NAUKI, content={"q": 2}))
        await wait_until(lambda: len(recorder.seen) == 2)

        assert recorder.seen == [("pytanie", {"q": 1}), ("krok_nauki", {"q": 2})]
    finally:
        await stop_actors([recorder], tasks)
    await assert_no_leaked_tasks()


@pytest.mark.asyncio
async def test_message_without_protocol_handler_goes_to_handle():
    router = MessageRouter()
    recorder = Recorder("Tutor-s1", router)
    tasks = await run_actors(recorder)
    try:
        router.send(msg("Tutor-s1", gaia_protocol=G.WERDYKT, content={"verdict": "ok"}))
        await wait_until(lambda: recorder.seen)

        assert recorder.seen == [("handle", {"verdict": "ok"})]
    finally:
        await stop_actors([recorder], tasks)


@pytest.mark.asyncio
async def test_default_handle_dead_letters_the_message_as_unhandled():
    router = MessageRouter()
    bare = Actor("Nadzorca-s1", router)
    tasks = await run_actors(bare)
    try:
        message = msg("Nadzorca-s1", gaia_protocol=G.WERDYKT)
        router.send(message)
        await wait_until(lambda: router.dead_letters)

        assert [(d.message, d.reason) for d in router.dead_letters] == [
            (message, DeadLetterReason.UNHANDLED)
        ]
        assert not tasks[0].done()  # the actor is still alive
    finally:
        await stop_actors([bare], tasks)


@pytest.mark.asyncio
async def test_sync_handlers_are_accepted():
    class Sync(Actor):
        def __init__(self, name, router):
            super().__init__(name, router)
            self.seen = []

        def on_pytanie(self, message):
            self.seen.append(message.content)

    router = MessageRouter()
    actor = Sync("Tutor-s1", router)
    tasks = await run_actors(actor)
    try:
        router.send(msg("Tutor-s1", content={"ok": True}))
        await wait_until(lambda: actor.seen)
        assert actor.seen == [{"ok": True}]
    finally:
        await stop_actors([actor], tasks)


@pytest.mark.asyncio
async def test_ask_inside_a_handler_resolves_on_the_correlated_reply():
    router = MessageRouter()
    asker, tutor = Asker("AgentStudenta-s1", router), Tutor("Tutor-s1", router)
    tasks = await run_actors(asker, tutor)
    try:
        router.send(msg("AgentStudenta-s1", gaia_protocol=G.START_SESJI, content={"id": "r1"}))
        await wait_until(lambda: asker.results and asker.seen)

        assert asker.results == [{"answer": 42}]
        # The unrelated message that arrived while the ask was pending was handled normally.
        assert asker.seen == [("krok_nauki", {})]
        reply = router.message_log.records()[-1].message
        assert (reply.in_reply_to, reply.sender, reply.receiver) == ("r1", "Tutor-s1", "AgentStudenta-s1")
    finally:
        await stop_actors([asker, tutor], tasks)


@pytest.mark.asyncio
async def test_reply_to_another_conversation_does_not_resolve_the_ask():
    router = MessageRouter()
    asker = Asker("AgentStudenta-s1", router)
    tutor = Recorder("Tutor-s1", router)
    tasks = await run_actors(asker, tutor)
    try:
        router.send(msg("AgentStudenta-s1", gaia_protocol=G.START_SESJI, content={"id": "r1"}))
        await wait_until(lambda: tutor.seen)  # the tutor got the question but will not answer
        router.send(
            msg("AgentStudenta-s1", sender="Tutor-s1", gaia_protocol=G.ODPOWIEDZ, in_reply_to="other")
        )
        await wait_until(lambda: asker.results)

        assert asker.results == ["timeout"]  # "other" is not the reply to "r1"
        # It was held while the handler waited, then delivered to a normal handler.
        await wait_until(lambda: ("odpowiedz", {}) in asker.seen)
    finally:
        await stop_actors([asker, tutor], tasks)


@pytest.mark.asyncio
async def test_ask_with_accept_waits_for_the_act_it_accepts():
    router = MessageRouter()
    asker, tutor = PatientAsker("AgentStudenta-s1", router), PoliteTutor("Tutor-s1", router)
    tasks = await run_actors(asker, tutor)
    try:
        router.send(msg("AgentStudenta-s1", gaia_protocol=G.START_SESJI, content={"id": "r1"}))
        await wait_until(lambda: asker.results)

        assert asker.results == [{"answer": 42}]  # the agree did not end the wait
        # The agree was held while the handler waited, then handled like any other message.
        await wait_until(lambda: asker.seen)
        assert [name for name, _ in asker.seen] == ["pytanie"]
        assert router.dead_letters == []
    finally:
        await stop_actors([asker, tutor], tasks)
    await assert_no_leaked_tasks()


@pytest.mark.asyncio
async def test_ask_without_accept_returns_the_first_reply_the_agree():
    router = MessageRouter()
    asker, tutor = Asker("AgentStudenta-s1", router), PoliteTutor("Tutor-s1", router)
    tasks = await run_actors(asker, tutor)
    try:
        router.send(msg("AgentStudenta-s1", gaia_protocol=G.START_SESJI, content={"id": "r1"}))
        await wait_until(lambda: asker.results)

        assert asker.results == [{}]  # the agree, as before
    finally:
        await stop_actors([asker, tutor], tasks)


@pytest.mark.asyncio
async def test_ask_times_out_when_no_reply_comes_and_leaves_no_stale_correlation():
    router = MessageRouter()
    asker = Asker("AgentStudenta-s1", router, timeout=0.1)  # times out long before wait_until does
    silent = Recorder("Tutor-s1", router)  # records the question, never answers
    tasks = await run_actors(asker, silent)
    try:
        router.send(msg("AgentStudenta-s1", gaia_protocol=G.START_SESJI, content={"id": "late"}))
        await wait_until(lambda: asker.results)

        assert asker.results == ["timeout"]
        assert asker._pending == {}
        # A reply arriving after the timeout is an ordinary message again.
        router.send(
            msg("AgentStudenta-s1", sender="Tutor-s1", gaia_protocol=G.ODPOWIEDZ, in_reply_to="late")
        )
        await wait_until(lambda: ("odpowiedz", {}) in asker.seen)
    finally:
        await stop_actors([asker, silent], tasks)


@pytest.mark.asyncio
async def test_ask_timeout_error_names_the_request():
    router = MessageRouter()
    actor, silent = Recorder("AgentStudenta-s1", router), Recorder("Tutor-s1", router)
    tasks = await run_actors(actor, silent)
    try:
        request = msg("Tutor-s1", sender=actor.name, reply_with="r-timeout")
        with pytest.raises(AskTimeoutError, match="r-timeout") as excinfo:
            await actor.ask(request, timeout=0.05)

        assert isinstance(excinfo.value, TimeoutError)
        assert excinfo.value.request is request
        assert excinfo.value.timeout == 0.05
        assert actor._pending == {}
        assert silent.seen == [("pytanie", {})]  # the request itself was delivered
    finally:
        await stop_actors([actor, silent], tasks)


@pytest.mark.asyncio
async def test_cancelling_an_ask_leaks_no_correlation():
    router = MessageRouter()
    actor, silent = Recorder("AgentStudenta-s1", router), Recorder("Tutor-s1", router)
    tasks = await run_actors(actor, silent)
    try:
        asking = asyncio.create_task(
            actor.ask(msg("Tutor-s1", sender=actor.name, reply_with="r-cancel"), timeout=5)
        )
        await wait_until(lambda: actor._pending)
        assert list(actor._pending) == ["r-cancel"]
        asking.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asking

        assert actor._pending == {}
        router.send(
            msg(actor.name, sender="Tutor-s1", gaia_protocol=G.ODPOWIEDZ, in_reply_to="r-cancel")
        )
        await wait_until(lambda: ("odpowiedz", {}) in actor.seen)
    finally:
        await stop_actors([actor, silent], tasks)


@pytest.mark.asyncio
async def test_ask_to_an_unknown_receiver_fails_at_once():
    router = MessageRouter()
    actor = Recorder("AgentStudenta-s1", router)
    tasks = await run_actors(actor)
    try:
        request = msg("Ghost", sender=actor.name)
        with pytest.raises(AskUndeliverableError) as excinfo:
            await actor.ask(request, timeout=5)

        assert excinfo.value.request is request
        assert actor._pending == {}
        assert router.dead_letters[0].reason is DeadLetterReason.UNKNOWN_RECEIVER
    finally:
        await stop_actors([actor], tasks)


@pytest.mark.asyncio
async def test_ask_is_sent_in_the_name_of_the_asking_actor():
    router = MessageRouter()
    actor, silent = Recorder("AgentStudenta-s1", router), Recorder("Tutor-s1", router)
    tasks = await run_actors(actor, silent)
    try:
        with pytest.raises(AskTimeoutError):
            await actor.ask(msg("Tutor-s1", sender="someone-else"), timeout=0.01)

        assert router.message_log.records()[0].message.sender == "AgentStudenta-s1"
    finally:
        await stop_actors([actor, silent], tasks)


@pytest.mark.asyncio
async def test_pending_ask_fails_when_the_actor_stops():
    router = MessageRouter()
    actor, silent = Recorder("AgentStudenta-s1", router), Recorder("Tutor-s1", router)
    tasks = await run_actors(actor, silent)
    asking = asyncio.create_task(actor.ask(msg("Tutor-s1", sender=actor.name), timeout=5))
    await wait_until(lambda: actor._pending)
    actor.request_stop()
    await stop_actors([actor, silent], tasks)

    with pytest.raises(ActorStoppedError, match="AgentStudenta-s1"):
        await asking
    await assert_no_leaked_tasks()


@pytest.mark.asyncio
async def test_failing_handler_makes_run_raise_actor_failure():
    router = MessageRouter()
    actor = Crasher("Tutor-s1", router)
    tasks = await run_actors(actor)
    message = msg("Tutor-s1")
    router.send(message)

    with pytest.raises(ActorFailure) as excinfo:
        await tasks[0]

    failure = excinfo.value
    assert failure.actor_name == "Tutor-s1"
    assert failure.message is message
    assert isinstance(failure.error, ValueError)
    assert failure.__cause__ is failure.error
    assert router.dead_letters[0].reason is DeadLetterReason.ACTOR_FAILED
    assert actor.shutdown_calls == 1
    assert "Tutor-s1" in str(failure)
    await assert_no_leaked_tasks()


@pytest.mark.asyncio
async def test_failing_startup_makes_run_raise_actor_failure():
    actor = StartupCrasher("Tutor-s1", MessageRouter())

    with pytest.raises(ActorFailure) as excinfo:
        await actor.run()

    assert excinfo.value.message is None
    assert isinstance(excinfo.value.error, RuntimeError)


@pytest.mark.asyncio
async def test_request_stop_lets_the_current_message_finish():
    router = MessageRouter()
    actor = Slow("Tutor-s1", router)
    tasks = await run_actors(actor)
    router.send(msg("Tutor-s1", content={"id": "first"}))
    router.send(msg("Tutor-s1", content={"id": "second"}))
    await wait_until(lambda: actor.started)  # "first" is being processed, "second" is queued
    actor.request_stop()

    await asyncio.wait_for(asyncio.gather(*tasks), timeout=2)

    assert actor.done == ["first"]  # the message being processed was completed
    assert actor.stopping and actor.mailbox.closed
    assert [m.content["id"] for m in actor.unprocessed()] == ["second"]  # kept for the owner


@pytest.mark.asyncio
async def test_run_refuses_to_start_twice():
    router = MessageRouter()
    actor = Recorder("Tutor-s1", router)
    tasks = await run_actors(actor)
    await asyncio.sleep(0)  # let the task start running the actor
    try:
        with pytest.raises(RuntimeError, match="already running"):
            await actor.run()
    finally:
        await stop_actors([actor], tasks)


@pytest.mark.asyncio
async def test_actor_ref_sends_by_name_and_reports_undeliverable_mail():
    router = MessageRouter()
    actor = Recorder("Tutor-s1", router)
    router.register("Tutor-s1", actor.mailbox)
    assert actor.ref("Ghost").send(msg("Ghost")) is False
    assert actor.tell("Ghost", msg("Ghost")) is False
    assert actor.tell("Tutor-s1", msg("anyone")) is True
    assert (await actor.mailbox.receive()).receiver == "Tutor-s1"
