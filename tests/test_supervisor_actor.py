"""The Nadzorca actor: every path to the end of a session, and crashes on the way."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager

import pytest
from conftest import SUBJECT
from orchestrator_support import Scripted, all_read, assert_no_leaked_tasks, wait_until

from agentic_tutor.acl import ACLMessage, InteractionProtocol, Performative
from agentic_tutor.acl import GaiaProtocol as G
from agentic_tutor.agents.supervisor import SupervisorAgent
from agentic_tutor.agents.supervisor_actor import SupervisorActor
from agentic_tutor.orchestrator import ActorSystem
from agentic_tutor.storage.sessions import SessionStore, open_session_store

pytestmark = pytest.mark.asyncio

P = Performative
NAMES = {
    "student": "AgentStudenta-s1",
    "researcher": "Researcher-s1",
    "diagnostician": "Diagnostyk-s1",
    "tutor": "Tutor-s1",
}
SUPERVISOR = "Nadzorca-s1"


class Session:
    """The other agents say only what the test tells them to say."""

    def __init__(self, system):
        self.system = system
        self.partners = {}
        self.closed = []

    def __getattr__(self, name):
        return self.partners[name].received

    def send(self, sender, gaia, performative, content=None, **fields):
        msg = ACLMessage(
            performative=performative,
            sender=NAMES[sender],
            receiver=SUPERVISOR,
            protocol=InteractionProtocol.FIPA_REQUEST,
            gaia_protocol=gaia,
            conversation_id="c",
            content=content or {},
            **fields,
        )
        self.system.router.send(msg)
        return msg

    async def last(self, partner, gaia, count=1):
        """The ``count``-th message of this protocol the partner got."""

        def found():
            return [m for m in self.partners[partner].received if m.gaia_protocol is gaia]

        await wait_until(lambda: len(found()) >= count)
        assert len(found()) == count
        return found()[-1]

    def answer(self, msg, performative, content=None, gaia=None):
        self.system.router.send(msg.reply(performative, content, gaia_protocol=gaia))

    # -- the usual steps ---------------------------------------------------

    def start(self, new=True):
        return self.send("student", G.START_SESJI, P.REQUEST, {"new_session": new})

    async def supplement(self, performative=P.INFORM, content=None):
        order = await self.last("researcher", G.ZLECENIE_UZUPELNIENIA_BAZY)
        self.answer(order, P.AGREE)
        self.answer(order, performative, content, gaia=G.WYNIK_UZUPELNIENIA)
        return order

    async def choose(self, mode, count=1):
        self.answer(await self.last("student", G.WYBOR_TRYBU, count), P.INFORM, {"mode": mode})

    async def diagnose(self):
        order = await self.last("diagnostician", G.ZLECENIE_DIAGNOZY)
        self.answer(order, P.AGREE)
        self.answer(order, P.INFORM, {"done": True})
        return order

    def report(self, performative=P.INFORM):
        self.send("tutor", G.ZGLOSZENIE_OPANOWANIA_ZAKRESU, performative)

    def leave(self):
        self.send("student", G.ZAKONCZENIE_SESJI, P.CANCEL)

    async def reach(self, phase):
        """Stop right after the Nadzorca has sent the message that opens ``phase``."""
        self.start()
        if phase == "supplement":
            return await self.last("researcher", G.ZLECENIE_UZUPELNIENIA_BAZY)
        await self.supplement()
        if phase == "mode":
            return await self.last("student", G.WYBOR_TRYBU)
        await self.choose("MUT" if phase == "questions" else "TUT")
        if phase == "questions":
            return await self.last("tutor", G.ZLECENIE_TRYBU_PYTAN)
        if phase == "teaching":
            await self.diagnose()
        return await self.last("diagnostician", G.ZLECENIE_DIAGNOZY)

    async def end(self):
        """ZamknięcieSesji to the student, sent exactly once and as the last message."""
        closing = await self.last("student", G.ZAMKNIECIE_SESJI)
        await wait_until(lambda: self.closed)
        await all_read(self.system, self.partners.values())
        assert self.student[-1] is closing
        assert {state.termination.value for state in self.closed} == {closing.content["termination"]}
        return closing


@pytest.fixture
def session():
    @asynccontextmanager
    async def start(actor=SupervisorActor, store=None, without=(), restarts=0):
        async with ActorSystem() as system:
            s = Session(system)
            for role, name in NAMES.items():
                if role not in without:
                    s.partners[role] = system.spawn(name, Scripted)
            system.spawn(
                SUPERVISOR, actor, SupervisorAgent("s1"), subject=SUBJECT, store=store or SessionStore(),
                on_closed=s.closed.append, **NAMES,
            )
            yield s
            assert system.restarts(SUPERVISOR) == restarts
        await assert_no_leaked_tasks()

    return start


# -- paths ------------------------------------------------------------------


async def test_tut_session_ends_with_success(session):
    store = SessionStore()
    async with session(store=store) as s:
        start = s.start()
        await s.supplement()
        await s.choose("TUT")
        order = await s.diagnose()
        s.report()
        closing = await s.end()
        assert [m.performative for m in s.student] == [P.AGREE, P.QUERY_REF, P.INFORM]
        assert closing.content["termination"] == "sukces"
        assert (closing.conversation_id, closing.in_reply_to) == (start.conversation_id, start.reply_with)
        # cancel in the conversations opened by the Nadzorca, inform to the others (11.1)
        assert (s.researcher[-1].performative, s.diagnostician[-1].performative) == (P.CANCEL, P.CANCEL)
        assert s.diagnostician[-1].conversation_id == order.conversation_id
        assert [(m.gaia_protocol, m.performative) for m in s.tutor] == [(G.ZAMKNIECIE_SESJI, P.INFORM)]
        assert s.system.dead_letters == []
        assert json.loads(store.load("s1"))["outbox"] == []  # nothing would be sent again


async def test_mut_session_is_ended_by_the_student(session):
    async with session() as s:
        order = await s.reach("questions")
        s.answer(order, P.AGREE)
        s.report()  # means nothing in this mode: a success requires TUT
        s.leave()
        closing = await s.end()
        assert (closing.performative, closing.content["termination"]) == (P.INFORM, "neutralne")
        assert s.tutor[-1].performative is P.CANCEL and s.tutor[-1].conversation_id == order.conversation_id
        assert s.diagnostician == []


async def test_continued_session_starts_with_the_choice_of_mode(session):
    async with session() as s:
        s.start(new=False)
        await s.choose("mut")
        await s.last("tutor", G.ZLECENIE_TRYBU_PYTAN)
        assert s.researcher == []
        s.leave()
        await s.end()  # the Tutor may have ordered a supplement
        assert [(m.gaia_protocol, m.performative) for m in s.researcher] == [(G.ZAMKNIECIE_SESJI, P.INFORM)]


@pytest.mark.parametrize("answer", [P.FAILURE, P.REFUSE])
async def test_failed_initial_supplement_ends_with_a_gap_message_and_failure(session, answer):
    async with session() as s:
        s.start()
        await s.supplement(answer)
        closing = await s.end()
        assert [m.gaia_protocol for m in s.student] == [G.START_SESJI, G.KOMUNIKAT_LUKI, G.ZAMKNIECIE_SESJI]
        assert (closing.performative, closing.content["termination"]) == (P.FAILURE, "porażka")


async def test_supplement_that_failed_technically_says_nothing_about_materials(session):
    async with session() as s:
        s.start()
        await s.supplement(P.FAILURE, {"error": "RateLimitError", "verdicts": []})
        closing = await s.end()
        assert [m.gaia_protocol for m in s.student] == [G.START_SESJI, G.ZAMKNIECIE_SESJI]
        assert (closing.content["termination"], closing.content["reason"]) == ("porażka", "RateLimitError")


async def test_error_next_to_real_verdicts_is_still_a_gap(session):
    async with session() as s:
        s.start()
        await s.supplement(P.FAILURE, {"error": "RateLimitError", "verdicts": [{"kind": "odrzucony"}]})
        closing = await s.end()
        assert G.KOMUNIKAT_LUKI in [m.gaia_protocol for m in s.student] and "reason" not in closing.content


async def test_unknown_mode_is_asked_again(session):
    async with session() as s:
        s.start(new=False)
        await s.choose("coś innego")
        await s.choose("TUT", count=2)
        await s.last("diagnostician", G.ZLECENIE_DIAGNOZY)


@pytest.mark.parametrize("phase", ["supplement", "mode", "diagnosis", "teaching", "questions"])
async def test_student_can_leave_in_every_phase(session, phase):
    async with session() as s:
        await s.reach(phase)
        s.leave()
        closing = await s.end()
        assert closing.content["termination"] == "neutralne" and "studenta" in closing.content["message"]
        told = {role for role in ("researcher", "diagnostician", "tutor") if s.partners[role].received}
        # Also the Tutor during the diagnosis: the gap list may already be on its way to it.
        by_phase = {"diagnosis": {"diagnostician", "tutor"}, "teaching": {"diagnostician", "tutor"}, "questions": {"tutor"}}
        assert told == {"researcher"} | by_phase.get(phase, set())
        assert all(s.partners[role].received[-1].gaia_protocol is G.ZAMKNIECIE_SESJI for role in told)


@pytest.mark.parametrize("phase", ["mode", "diagnosis", "questions"])
@pytest.mark.parametrize("answer", [P.REFUSE, P.FAILURE])
async def test_an_order_that_is_not_done_ends_the_session_neutrally_with_the_reason(session, phase, answer):
    async with session() as s:
        s.answer(await s.reach(phase), answer)
        closing = await s.end()
        assert closing.content["termination"] == "neutralne"
        assert closing.content["reason"] and "techniczn" in closing.content["message"]


async def test_tutor_that_cannot_go_on_ends_the_session_neutrally(session):
    async with session() as s:
        await s.reach("teaching")
        s.report(P.FAILURE)
        closing = await s.end()
        assert closing.content["termination"] == "neutralne" and closing.content["reason"]


@pytest.mark.parametrize("missing, termination", [("researcher", "porażka"), ("diagnostician", "neutralne")])
async def test_an_order_that_cannot_be_delivered_ends_the_session(session, missing, termination):
    async with session(without=[missing]) as s:
        s.start(new=missing == "researcher")
        if missing == "diagnostician":
            await s.choose("TUT")
        assert (await s.end()).content["termination"] == termination
        assert "reason" in s.student[-1].content and G.KOMUNIKAT_LUKI not in [m.gaia_protocol for m in s.student]


async def test_session_of_a_student_who_is_gone_is_closed(session):
    async with session(without=["student"]) as s:
        s.start(new=False)
        await wait_until(lambda: s.closed)
        assert s.closed[0].termination.value == "neutralne"


@pytest.mark.parametrize("first", ["student", "tutor"])
async def test_end_by_the_student_and_by_the_tutor_at_once_closes_once(session, first):
    async with session() as s:
        await s.reach("teaching")
        for step in (s.leave, s.report) if first == "student" else (s.report, s.leave):
            step()
        s.start()
        await s.last("student", G.START_SESJI, count=2)  # everything before it has been handled
        closing = await s.last("student", G.ZAMKNIECIE_SESJI)
        assert closing.content["termination"] == ("neutralne" if first == "student" else "sukces")
        assert len(s.closed) == 1


async def test_error_of_whoever_waits_for_the_end_does_not_crash_the_supervisor(session):
    async with session() as s:
        s.system.instance(SUPERVISOR).on_closed = lambda state: 1 / 0
        await s.reach("mode")
        s.leave()
        s.start()
        await s.last("student", G.START_SESJI, count=2)


async def test_second_start_is_refused_and_a_repeated_one_ignored(session):
    async with session() as s:
        start = s.start()
        s.system.router.send(start)
        s.start()
        refusal = await s.last("student", G.START_SESJI, count=2)
        assert refusal.performative is P.REFUSE
        await s.last("researcher", G.ZLECENIE_UZUPELNIENIA_BAZY)


async def test_stray_messages_change_nothing(session):
    async with session() as s:
        s.leave()  # before StartSesji
        await s.reach("mode")
        s.send("researcher", G.WYNIK_UZUPELNIENIA, P.FAILURE, in_reply_to="something else")
        s.send("tutor", G.ZAKONCZENIE_SESJI, P.CANCEL)  # only the student may end the session
        s.report()  # no mode chosen yet
        await s.choose("TUT")
        await s.last("diagnostician", G.ZLECENIE_DIAGNOZY)
        assert not s.closed


# -- crashes ----------------------------------------------------------------


def crashing(*crashes, where="_react"):
    """A Nadzorca that crashes on messages of the protocols ``crashes``, once for each entry."""
    left = list(crashes)

    def crash(gaia):
        if gaia in left:
            left.remove(gaia)
            raise RuntimeError("crash")

    class Crashing(SupervisorActor):
        def _react(self, msg):
            if where == "_react" and msg.performative is not P.AGREE:
                outbox, self.now.outbox = self.now.outbox, [msg]  # a half-done step must leave no trace
                crash(msg.gaia_protocol)
                self.now.outbox = outbox
            super()._react(msg)

        def tell(self, to, msg):
            if where == "before sending":
                crash(msg.gaia_protocol)
            delivered = super().tell(to, msg)
            if where == "after sending":
                crash(msg.gaia_protocol)
            return delivered

    return Crashing


STEPS = [G.START_SESJI, G.WYNIK_UZUPELNIENIA, G.WYBOR_TRYBU, G.ZLECENIE_DIAGNOZY, G.ZGLOSZENIE_OPANOWANIA_ZAKRESU]


@pytest.mark.parametrize("gaia", STEPS)
async def test_crash_on_a_message_does_not_lose_it(session, gaia):
    async with session(crashing(gaia), restarts=1) as s:
        await s.reach("teaching")
        s.report()
        assert (await s.end()).content["termination"] == "sukces"
        assert [m.gaia_protocol for m in s.student] == [G.START_SESJI, G.WYBOR_TRYBU, G.ZAMKNIECIE_SESJI]


@pytest.mark.parametrize("gaia", [*STEPS, G.ZAKONCZENIE_SESJI])
async def test_second_crash_on_the_same_message_closes_the_session(session, gaia):
    async with session(crashing(gaia, gaia), restarts=2) as s:
        s.start()
        steps = [s.supplement, lambda: s.choose("TUT"), s.diagnose]
        for step in steps[: STEPS.index(gaia)] if gaia in STEPS else steps:
            await step()
        if gaia is G.ZAKONCZENIE_SESJI:
            s.leave()
        elif gaia is G.ZGLOSZENIE_OPANOWANIA_ZAKRESU:
            s.report()
        closing = await s.end()
        assert closing.content["termination"] == "neutralne" and gaia.value in closing.content["reason"]


async def test_crash_between_the_decision_to_close_and_the_messages_closes_once(session):
    async with session(crashing(G.ZAMKNIECIE_SESJI, where="before sending"), restarts=1) as s:
        await s.reach("teaching")
        s.report()
        assert (await s.end()).content["termination"] == "sukces"
        assert all(len([m for m in s.partners[role].received if m.gaia_protocol is G.ZAMKNIECIE_SESJI]) == 1 for role in NAMES)


async def test_crash_after_sending_repeats_the_same_order(session):
    """The Researcher recognises the repeat by ``reply_with``."""
    crash = crashing(G.ZLECENIE_UZUPELNIENIA_BAZY, where="after sending")
    async with session(crash, restarts=1) as s:
        s.start()
        await wait_until(lambda: len(s.researcher) == 2)
        assert s.researcher[0] == s.researcher[1]


async def test_crashes_on_different_messages_are_counted_apart(session):
    async with session(crashing(G.START_SESJI, G.WYNIK_UZUPELNIENIA), restarts=2) as s:
        await s.reach("mode")
        assert not s.closed


async def test_crashes_after_the_end_do_not_close_the_session_again(session):
    async with session(crashing(*[G.ZAKONCZENIE_SESJI] * 2), restarts=2) as s:
        await s.reach("teaching")
        s.report()
        await s.end()
        s.leave()
        s.start()
        await s.last("student", G.START_SESJI, count=2)
        assert (await s.last("student", G.ZAMKNIECIE_SESJI)).content["termination"] == "sukces"


async def test_failed_writes_do_not_open_a_closed_session_again(session):
    store = SessionStore()
    async with session(store=store, restarts=1) as s:
        await s.reach("teaching")
        store.close()  # every write fails from now on
        s.report()
        await s.end()

        def crash(msg):
            raise RuntimeError

        s.system.instance(SUPERVISOR)._react = crash
        s.leave()
        await wait_until(lambda: s.system.restarts(SUPERVISOR) == 1)
        s.leave()
        s.start()
        await s.last("student", G.START_SESJI, count=2)
        await s.last("student", G.ZAMKNIECIE_SESJI)


async def test_snapshot_survives_in_the_file_until_it_is_discarded(tmp_path):
    first = open_session_store(tmp_path / "data")
    first.save("s1", "old")
    first.save("s1", "new")
    second = open_session_store(tmp_path / "data")
    assert (second.load("s1"), second.load("s2")) == ("new", None)
    first.discard("s1")
    assert first.load("s1") is None and open_session_store(tmp_path / "data").load("s1") is None


async def test_session_that_cannot_be_discarded_in_the_file_is_still_forgotten(tmp_path):
    store = open_session_store(tmp_path)
    store.save("s1", "old")
    store.close()
    store.discard("s1")
    assert store.load("s1") is None
