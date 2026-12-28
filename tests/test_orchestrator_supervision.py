"""The supervision tree: restarts within a budget, escalation, graceful stop, broadcast."""

from __future__ import annotations

import asyncio

import pytest
from orchestrator_support import assert_no_leaked_tasks, msg, reply_to, wait_until

from agentic_tutor.acl import ACLMessage
from agentic_tutor.acl import GaiaProtocol as G
from agentic_tutor.orchestrator.actor import Actor, ActorFailure
from agentic_tutor.orchestrator.router import DeadLetterReason
from agentic_tutor.orchestrator.supervision import ActorSystem, RestartPolicy

pytestmark = pytest.mark.asyncio

STORM = RestartPolicy(max_restarts=2, window=10.0)


class Echo(Actor):
    """Answers questions; a question with ``boom`` crashes it."""

    def __init__(self, name: str, router) -> None:
        super().__init__(name, router)
        self.seen: list[str] = []
        self.shutdown_calls = 0

    async def on_pytanie(self, message: ACLMessage) -> None:
        if message.content["id"] == "boom":
            raise RuntimeError("boom")
        self.seen.append(message.content["id"])
        self.ref(message.sender).send(reply_to(message, {"id": message.content["id"]}))

    async def handle(self, message: ACLMessage) -> None:
        self.seen.append(message.gaia_protocol.value)

    def shutdown(self) -> None:
        self.shutdown_calls += 1


class StartupCrasher(Actor):
    async def startup(self) -> None:
        raise RuntimeError("cannot start")


class Slow(Actor):
    def __init__(self, name: str, router, delay: float) -> None:
        super().__init__(name, router)
        self.delay = delay
        self.started: list[str] = []
        self.done: list[str] = []

    async def on_pytanie(self, message: ACLMessage) -> None:
        self.started.append(message.content["id"])
        await asyncio.sleep(self.delay)
        self.done.append(message.content["id"])


def reasons(system: ActorSystem) -> list[DeadLetterReason]:
    """Dead-letter reasons, ignoring replies to the unregistered sender ``tester``."""
    return [
        letter.reason
        for letter in system.dead_letters
        if letter.reason is not DeadLetterReason.UNKNOWN_RECEIVER
    ]


async def test_spawn_starts_the_actor_and_it_answers_a_question():
    async with ActorSystem() as system:
        echo = system.spawn("Tutor-s1", Echo)

        assert system.running("Tutor-s1") and system.instance("Tutor-s1") is echo
        assert system.router.names == ["Tutor-s1"]
        reply = await echo.ask(msg("Tutor-s1", sender="AgentStudenta-s1", content={"id": "q1"}), timeout=2)

        assert reply.content == {"id": "q1"}
    await assert_no_leaked_tasks()


async def test_crashed_child_is_restarted_with_a_fresh_instance_and_keeps_working():
    async with ActorSystem() as system:
        first = system.spawn("Tutor-s1", Echo)
        for question in ("before", "boom", "after"):
            system.router.send(msg("Tutor-s1", content={"id": question}))
        await wait_until(lambda: system.restarts("Tutor-s1") == 1 and len(system.instance("Tutor-s1").seen) == 1)

        fresh = system.instance("Tutor-s1")
        assert fresh is not first  # a new object ...
        assert first.seen == ["before"] and fresh.seen == ["after"]  # ... with fresh state
        assert first.shutdown_calls == 1
        assert system.running("Tutor-s1")
        assert reasons(system) == [DeadLetterReason.ACTOR_FAILED]  # only "boom" was lost
        assert system.failure is None
    await assert_no_leaked_tasks()


async def test_restart_storm_escalates_to_the_root_which_stops_the_whole_tree():
    async with ActorSystem() as system:
        system.spawn("Nadzorca-s1", Echo)
        system.spawn("Diagnostyk-s1", StartupCrasher, policy=STORM)

        failure = await asyncio.wait_for(system.wait(), timeout=5)

        assert isinstance(failure, ActorFailure)
        assert failure.actor_name == "Diagnostyk-s1"
        assert system.failure is failure
        assert system.restarts("Diagnostyk-s1") == 2
        assert not system.running("Diagnostyk-s1")
        assert not system.running("Nadzorca-s1")  # the sibling was stopped too
    await assert_no_leaked_tasks()
    assert len(system.message_log) == 0  # the log is still readable after the tree stopped


async def test_restart_budget_is_per_time_window():
    async with ActorSystem() as system:
        system.spawn("Tutor-s1", Echo, policy=RestartPolicy(max_restarts=1, window=0.05))

        system.router.send(msg("Tutor-s1", content={"id": "boom"}))
        await wait_until(lambda: system.restarts("Tutor-s1") == 1)
        await asyncio.sleep(0.1)  # the first restart leaves the window ...
        system.router.send(msg("Tutor-s1", content={"id": "boom"}))

        await wait_until(lambda: system.restarts("Tutor-s1") == 2)  # ... so a second one is allowed
        assert system.running("Tutor-s1") and system.failure is None
    await assert_no_leaked_tasks()


async def test_child_supervisor_that_gives_up_is_restarted_as_a_whole():
    async with ActorSystem(policy=RestartPolicy(max_restarts=1, window=10.0)) as system:
        session = system.add_supervisor("session-s1")
        session.spawn("Diagnostyk-s1", StartupCrasher, policy=RestartPolicy(max_restarts=0))
        first_tutor = session.spawn("Tutor-s1", Echo)

        await wait_until(lambda: system.restarts("session-s1") == 1)

        fresh_tutor = system.instance("Tutor-s1")
        assert fresh_tutor is not first_tutor  # every child of the node was rebuilt
        assert system.actor_names() == [] and system.supervisor_names() == ["session-s1"]
        assert session.actor_names() == ["Diagnostyk-s1", "Tutor-s1"]

        failure = await asyncio.wait_for(system.wait(), timeout=5)  # the node gives up again

        assert failure.actor_name == "Diagnostyk-s1"  # the root then stops the tree
        assert system.restarts("session-s1") == 1
        assert not system.running("Tutor-s1")
    await assert_no_leaked_tasks()


async def test_independent_node_that_gives_up_stops_alone_and_its_names_are_free_again():
    ended = []
    async with ActorSystem() as system:
        other = system.spawn("Tutor-s2", Echo)
        node = system.add_supervisor("session-s1", on_end=ended.append)
        node.spawn("Diagnostyk-s1", StartupCrasher, policy=STORM)
        node.spawn("Tutor-s1", Echo)
        await wait_until(lambda: ended)

        assert ended == [node] and node.failure.actor_name == "Diagnostyk-s1"
        assert system.failure is None and system.instance("Tutor-s2") is other
        assert system.router.names == ["Tutor-s2"] and system.supervisor_names() == []
        system.add_supervisor("session-s1", on_end=ended.append).spawn("Tutor-s1", Echo)
        assert system.running("Tutor-s1")
    assert len(ended) == 2  # stopping the system ends the nodes too
    await assert_no_leaked_tasks()


async def test_retired_node_stops_when_its_actors_have_read_their_mail():
    ended = []

    class Last(Slow):
        async def on_pytanie(self, message):
            node.retire()  # by one of its own actors
            await super().on_pytanie(message)

    async with ActorSystem() as system:
        node = system.add_supervisor("session-s1", on_end=lambda node: ended.append(node) or 1 / 0)
        last = node.spawn("Tutor-s1", Last, 0.01)
        for question in "abc":
            system.router.send(msg("Tutor-s1", content={"id": question}))
        await wait_until(lambda: ended)
        assert last.done == ["a", "b", "c"] and reasons(system) == []
        assert not system.running("Tutor-s1") and node.failure is None and system.failure is None
    assert ended == [node]
    await assert_no_leaked_tasks()


async def test_retiring_twice_stops_the_node_once():
    async with ActorSystem() as system:
        ended = []
        node = system.add_supervisor("session-s1", on_end=ended.append)
        node.spawn("Tutor-s1", Echo)
        node.retire()
        node.retire()
        assert len([t for t in asyncio.all_tasks() if t.get_name() == "retire:session-s1"]) == 1
        await wait_until(lambda: ended)
    await assert_no_leaked_tasks()


async def test_actor_that_never_finishes_does_not_hold_up_a_retired_node():
    ended = []
    async with ActorSystem(stop_timeout=0.05) as system:
        node = system.add_supervisor("session-s1", on_end=ended.append)
        stuck = node.spawn("Tutor-s1", Slow, 3600)
        system.router.send(msg("Tutor-s1", content={"id": "never"}))
        await wait_until(lambda: stuck.started)
        node.retire()
        await wait_until(lambda: ended)
    await assert_no_leaked_tasks()


async def test_graceful_stop_lets_an_actor_finish_its_current_message():
    async with ActorSystem() as system:
        slow = system.spawn("Tutor-s1", Slow, 0.05)
        system.router.send(msg("Tutor-s1", content={"id": "first"}))
        system.router.send(msg("Tutor-s1", content={"id": "second"}))
        await wait_until(lambda: slow.started)

    assert slow.done == ["first"]  # it completed what it was doing ...
    assert reasons(system) == [DeadLetterReason.ACTOR_STOPPED]  # ... but did not start the next one
    assert system.dead_letters[0].message.content == {"id": "second"}
    assert system.router.names == []  # nothing stays registered
    await assert_no_leaked_tasks()


async def test_actor_still_busy_after_the_grace_period_is_cancelled():
    async with ActorSystem(stop_timeout=0.05) as system:
        stuck = system.spawn("Tutor-s1", Slow, 3600)
        system.router.send(msg("Tutor-s1", content={"id": "never"}))
        await wait_until(lambda: stuck.started)

    assert stuck.done == []
    assert reasons(system) == [DeadLetterReason.ACTOR_CANCELLED]
    await assert_no_leaked_tasks()


async def test_stopping_again_does_not_dead_letter_the_same_mail_twice():
    async with ActorSystem(stop_timeout=0.05) as system:
        stuck = system.spawn("Tutor-s1", Slow, 3600)
        for name in ("busy", "held-1", "held-2"):
            system.router.send(msg("Tutor-s1", content={"id": name}))
        await wait_until(lambda: stuck.started)
        await system.stop()
        await system.stop()
    # ... and __aexit__ stops a third time.

    assert [(letter.reason, letter.message.content["id"]) for letter in system.dead_letters] == [
        (DeadLetterReason.ACTOR_CANCELLED, "busy"),
        (DeadLetterReason.ACTOR_STOPPED, "held-1"),
        (DeadLetterReason.ACTOR_STOPPED, "held-2"),
    ]
    await assert_no_leaked_tasks()


async def test_cancelling_an_actor_task_leaves_no_receive_that_steals_mail():
    async with ActorSystem(stop_timeout=0.05) as system:
        stuck = system.spawn("Tutor-s1", Slow, 3600)
        system.router.send(msg("Tutor-s1", content={"id": "busy"}))
        await wait_until(lambda: stuck.started)
        task = next(t for t in asyncio.all_tasks() if t.get_name() == "actor:Tutor-s1")
        task.cancel()  # from outside the runtime, with the mailbox still open
        await asyncio.gather(task, return_exceptions=True)
        system.router.send(msg("Tutor-s1", content={"id": "after"}))
        await asyncio.sleep(0.01)

    assert [(letter.reason, letter.message.content["id"]) for letter in system.dead_letters] == [
        (DeadLetterReason.ACTOR_CANCELLED, "busy"),
        (DeadLetterReason.ACTOR_STOPPED, "after"),  # still in the mailbox, not lost
    ]
    await assert_no_leaked_tasks()


async def test_no_task_survives_the_context_manager():
    async with ActorSystem() as system:
        session = system.add_supervisor("session-s1")
        session.spawn("Tutor-s1", Echo)
        session.spawn("Researcher-s1", Echo)
        system.spawn("Nadzorca-s1", Echo)
        system.router.subscribe(lambda record: None)
        for name in ("Tutor-s1", "Researcher-s1"):
            system.router.send(msg(name, content={"id": "go"}))
        await wait_until(lambda: all(
            system.instance(name).seen == ["go"] for name in ("Tutor-s1", "Researcher-s1")
        ))
        assert len(system.message_log) >= 2

    await assert_no_leaked_tasks()  # nothing is once the block is left
    assert not system.running("Nadzorca-s1")
    with pytest.raises(RuntimeError, match="stopped"):
        system.spawn("Late-s1", Echo)
    with pytest.raises(RuntimeError, match="stopped"):
        session.spawn("Late-s1", Echo)


async def test_stop_can_be_called_by_hand_and_then_wait_reports_a_normal_stop():
    async with ActorSystem() as system:
        system.spawn("Tutor-s1", Echo)
        await system.stop()
        await system.stop()  # idempotent

        assert await system.wait() is None
        assert system.failure is None
    await assert_no_leaked_tasks()


async def test_leaving_the_block_because_of_an_error_stops_everything():
    with pytest.raises(RuntimeError, match="session broke"):
        async with ActorSystem() as system:
            system.spawn("Tutor-s1", Echo)
            system.router.send(msg("Tutor-s1", content={"id": "boom"}))  # crashes and restarts
            await wait_until(lambda: system.restarts("Tutor-s1") == 1)
            raise RuntimeError("session broke")

    await assert_no_leaked_tasks()
    assert not system.running("Tutor-s1")


async def test_stopping_one_node_leaves_its_siblings_running():
    async with ActorSystem() as system:
        session = system.add_supervisor("session-s1")
        session.spawn("Tutor-s1", Echo)
        system.spawn("Nadzorca-s1", Echo)

        await session.stop()

        assert not system.running("Tutor-s1")
        assert system.running("Nadzorca-s1")
        assert session.stopping and not system.stopping
        with pytest.raises(RuntimeError, match="stopped"):
            session.spawn("Late-s1", Echo)
    await assert_no_leaked_tasks()


async def test_broadcast_reaches_every_registered_agent():
    async with ActorSystem() as system:
        session = system.add_supervisor("session-s1")
        system.spawn("AgentStudenta-s1", Echo)
        session.spawn("Tutor-s1", Echo)

        sent = system.broadcast(lambda name: msg(name, sender="Nadzorca-s1", gaia_protocol=G.ZAMKNIECIE_SESJI))

        assert sent == ["AgentStudenta-s1", "Tutor-s1"]
        await wait_until(lambda: all(
            system.instance(name).seen == ["ZamknięcieSesji"] for name in sent
        ))
        logged = [record.message for record in system.message_log]
        assert [(m.receiver, m.gaia_protocol) for m in logged] == [
            ("AgentStudenta-s1", G.ZAMKNIECIE_SESJI), ("Tutor-s1", G.ZAMKNIECIE_SESJI)
        ]


async def test_broadcast_skips_excluded_agents():
    async with ActorSystem() as system:
        for name in ("AgentStudenta-s1", "Nadzorca-s1", "Tutor-s1", "Reviewer-Analiza_zespolona"):
            system.spawn(name, Echo)

        sent = system.broadcast(
            lambda name: msg(name, sender="Nadzorca-s1", gaia_protocol=G.ZAMKNIECIE_SESJI),
            exclude={"Nadzorca-s1", "Reviewer-Analiza_zespolona"},  # sender; shared by sessions
        )

        assert sent == ["AgentStudenta-s1", "Tutor-s1"]
        assert [record.message.receiver for record in system.message_log] == sent


async def test_broadcast_builds_a_different_message_per_agent():
    async with ActorSystem() as system:
        system.spawn("Tutor-s1", Echo)
        system.spawn("Researcher-s1", Echo)

        system.broadcast(lambda name: msg(name, content={"id": name}))
        await wait_until(lambda: all(len(system.instance(n).seen) == 1 for n in ("Tutor-s1", "Researcher-s1")))

        assert system.instance("Tutor-s1").seen == ["Tutor-s1"]
        assert system.instance("Researcher-s1").seen == ["Researcher-s1"]


async def test_spawn_rejects_misnamed_and_duplicate_children():
    async with ActorSystem() as system:
        system.spawn("Tutor-s1", Echo)
        with pytest.raises(ValueError, match="already a child"):
            system.spawn("Tutor-s1", Echo)
        with pytest.raises(ValueError, match="already a child"):
            system.add_supervisor("Tutor-s1")
        with pytest.raises(ValueError, match="is called"):
            system.spawn("Tutor-s2", lambda: Echo("Tutor-s1", system.router))
        with pytest.raises(TypeError, match="Actor subclass"):
            system.spawn("Tutor-s3", dict)
        with pytest.raises(TypeError, match="extra arguments"):
            system.spawn("Tutor-s4", lambda: Echo("Tutor-s4", system.router), 1)

        assert system.actor_names() == ["Tutor-s1"]
        assert system.instance("nobody") is None
        assert not system.running("nobody") and system.restarts("nobody") == 0
    await assert_no_leaked_tasks()


async def test_a_factory_is_called_again_for_every_restart():
    built: list[str] = []

    async with ActorSystem() as system:
        def make() -> Echo:
            actor = Echo("Tutor-s1", system.router)
            built.append(actor.mailbox.__repr__())
            return actor

        system.spawn("Tutor-s1", make, policy=STORM)
        system.router.send(msg("Tutor-s1", content={"id": "boom"}))
        await wait_until(lambda: system.restarts("Tutor-s1") == 1)

        assert len(built) == 2


async def test_actor_that_cannot_be_rebuilt_makes_the_tree_give_up():
    calls = 0

    def flaky_factory() -> Echo:
        nonlocal calls
        calls += 1
        if calls > 1:
            raise RuntimeError("database is gone")
        return Echo("Tutor-s1", system.router)

    async with ActorSystem() as system:
        system.spawn("Tutor-s1", flaky_factory, policy=STORM)
        system.spawn("Nadzorca-s1", Echo)
        system.router.send(msg("Tutor-s1", content={"id": "boom"}))

        failure = await asyncio.wait_for(system.wait(), timeout=5)

        assert failure.actor_name == "Tutor-s1" and isinstance(failure.error, RuntimeError)
        assert system.restarts("Tutor-s1") == 1  # one restart was attempted, and it failed
        assert not system.running("Tutor-s1") and not system.running("Nadzorca-s1")
    await assert_no_leaked_tasks()
    assert system.router.names == []
