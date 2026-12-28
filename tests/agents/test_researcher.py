"""The Researcher actor: its protocols against a scripted student, Reviewer and requester."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest
from conftest import SUBJECT, EmptySearch, FakeLLM
from orchestrator_support import Scripted, SlowTool, act, assert_no_leaked_tasks, wait_until

from agentic_tutor.acl import ACLMessage, InteractionProtocol, Performative
from agentic_tutor.acl import GaiaProtocol as G
from agentic_tutor.agents.researcher import ResearcherAgent, RevisedMaterial
from agentic_tutor.agents.researcher_actor import ResearcherActor
from agentic_tutor.ontology import (
    Fragment,
    LearningGoal,
    Material,
    SourceType,
    Verdict,
    VerdictKind,
)
from agentic_tutor.orchestrator import ActorSystem
from agentic_tutor.storage.knowledge_base import KnowledgeBaseWriter

pytestmark = pytest.mark.asyncio

P = Performative
RESEARCHER, REVIEWER, STUDENT, REQUESTER = "Researcher-s1", "Reviewer-x", "AgentStudenta-s1", "Tutor-s1"
ACCEPT = Verdict(material_id="m", kind=VerdictKind.ACCEPTED, fragment_ids=["frag-1"])
REVISE = Verdict(material_id="m", kind=VerdictKind.NEEDS_REVISION, justification="Popraw wzór.")
REJECT = Verdict(material_id="m", kind=VerdictKind.REJECTED, justification="Nie na temat.")


def verdict(value):
    return lambda msg: [
        msg.reply(P.AGREE),
        msg.reply(P.INFORM, {"verdict": value.model_dump(mode="json")}, gaia_protocol=G.WERDYKT),
    ]


def goal(text="residua", materials=()):
    content = {"goal": text, "materials": [m.model_dump(mode="json") for m in materials]}
    return lambda msg: [msg.reply(P.INFORM, content, gaia_protocol=G.PRZEKAZANIE_CELU_I_MATERIALOW)]


class Search:
    def __init__(self, count):
        self.found = [
            Material(id=f"ext-{i}", title="t", content=f"treść {i}", source=f"src-{i}", source_type=SourceType.EXTERNAL)
            for i in range(count)
        ]

    def search(self, subject, query, *, limit=5):
        return self.found[:limit]


class Session:
    def __init__(self, system, reviewer, student, requester):
        self.system, self.reviewer, self.student, self.requester = system, reviewer, student, requester

    def send(self, gaia, content=None, performative=P.REQUEST):
        msg = ACLMessage(
            performative=performative,
            sender=REQUESTER,
            receiver=RESEARCHER,
            protocol=InteractionProtocol.FIPA_REQUEST,
            gaia_protocol=gaia,
            conversation_id=f"s1-{gaia.value}",
            content=content or {},
        )
        self.system.router.send(msg)
        return msg

    def request(self):
        return self.send(G.ZADANIE_UZUPELNIENIA, {"subject": SUBJECT, "goal": "residua", "topic": "residua"})

    def order(self):
        return self.send(G.ZLECENIE_UZUPELNIENIA_BAZY, {"subject": SUBJECT, "new_session": True})

    async def answers(self, count):
        await wait_until(lambda: len(self.requester.received) >= count)
        return self.requester.received

    async def result(self):
        """WynikUzupełnienia of the only order, after its ``agree``."""
        agree, result = await self.answers(2)
        assert agree.performative is P.AGREE
        assert result.gaia_protocol is G.WYNIK_UZUPELNIENIA
        return result


@pytest.fixture
def session(kb):
    @asynccontextmanager
    async def start(*, reviewer=(), student=(), search=None, llm=None, max_attempts=3, learning_goal=None, **options):
        options = {"pauses": (0, 0), **options}
        agent = ResearcherAgent("s1", llm or FakeLLM(), search or Search(4), kb, max_attempts=max_attempts)
        async with ActorSystem() as system:
            system.spawn(RESEARCHER, ResearcherActor, agent, student=STUDENT, reviewer=REVIEWER,
                         goal=learning_goal or LearningGoal(subject=SUBJECT), **options)
            yield Session(
                system,
                system.spawn(REVIEWER, Scripted, reviewer) if reviewer is not None else None,
                system.spawn(STUDENT, Scripted, student),
                system.spawn(REQUESTER, Scripted),
            )
        await assert_no_leaked_tasks()

    return start


async def test_point_request_ends_after_the_first_acceptance(session):
    async with session(reviewer=[verdict(REJECT), verdict(ACCEPT)]) as s:
        request = s.request()
        result = await s.result()

        assert result.performative is P.INFORM
        assert (result.conversation_id, result.in_reply_to) == (request.conversation_id, request.reply_with)
        assert (result.content["attempts"], result.content["new_fragment_ids"]) == (1, ["frag-1"])
        assert [m.content["material"]["id"] for m in s.reviewer.received] == ["ext-0", "ext-1"]
        assert len({m.conversation_id for m in s.reviewer.received}) == 1  # one conversation per cycle (11.2)
        assert not s.system.dead_letters


async def test_initial_order_asks_the_student_and_sends_course_materials_first(session, kb):
    lecture = Material(title="w", content="wykład", source="w.pdf#1", source_type=SourceType.COURSE)
    async with session(
        student=[goal("szereg Laurenta", [lecture])], reviewer=[verdict(ACCEPT)] * 2, search=Search(1)
    ) as s:
        s.order()
        assert (await s.result()).performative is P.INFORM

        assert [m.gaia_protocol for m in s.student.received] == [G.PROSBA_O_MATERIALY]
        assert [m.content["material"]["id"] for m in s.reviewer.received] == [lecture.id, "ext-0"]
        assert kb.goal(SUBJECT) == "szereg Laurenta"


async def test_counter_ends_the_cycle_and_the_result_is_a_failure(session):
    llm = FakeLLM()
    async with session(reviewer=[verdict(REVISE)] * 5, llm=llm) as s:
        s.request()
        result = await s.result()

        assert (result.performative, result.content["attempts"]) == (P.FAILURE, 3)
        assert len(s.reviewer.received) == 3
        assert llm.count("RevisedMaterial") == 2


@pytest.mark.parametrize("answer", [P.REFUSE, P.FAILURE])
async def test_verification_that_was_not_done_is_not_an_attempt(session, answer):
    async with session(reviewer=[act(answer), verdict(ACCEPT)]) as s:
        s.request()
        result = await s.result()
        assert (result.performative, result.content["attempts"]) == (P.INFORM, 0)


async def test_silent_reviewer_ends_the_cycle_and_its_late_verdict_is_ignored(session):
    async with session(reviewer=[None], verdict_timeout=0.01) as s:
        s.request()
        result = await s.result()
        assert (result.performative, result.content["error"]) == (P.FAILURE, "AskTimeoutError")
        assert len(s.reviewer.received) == 1

        for late in verdict(ACCEPT)(s.reviewer.received[0]):
            s.system.router.send(late)
        s.request()  # still works
        await s.answers(3)
        assert not s.system.dead_letters


async def test_missing_reviewer_is_reported_to_the_requester(session):
    async with session(reviewer=None) as s:
        s.request()
        assert (await s.result()).content["error"] == "AskUndeliverableError"


async def test_refusing_student_ends_the_order(session):
    async with session(student=[act(P.REFUSE)]) as s:
        s.order()
        assert (await s.result()).performative is P.FAILURE
        assert not s.reviewer.received


async def test_goal_belongs_to_the_session_not_to_the_subject(session, kb):
    mine = LearningGoal(subject=SUBJECT)
    async with session(student=[goal("residua")], reviewer=[verdict(ACCEPT)] * 5, learning_goal=mine) as s:
        s.order()
        s.send(G.ZADANIE_UZUPELNIENIA, {"subject": SUBJECT, "topic": "biegun"})  # the Tutor knows no goal
        await s.answers(4)
        kb.remember_goal(SUBJECT, "szeregi Fouriera")  # another session of the subject
        assert mine.text == "residua"
        assert s.reviewer.received[-1].content["goal"] == "residua"


async def test_repeated_order_is_done_once(session):
    async with session(student=[goal()], reviewer=[verdict(ACCEPT)] * 5) as s:
        order = s.order()
        await s.result()
        s.system.router.send(order)
        s.request()  # handled after the repeat
        answers = await s.answers(4)
        assert [m.gaia_protocol for m in answers[2:]] == [G.ZADANIE_UZUPELNIENIA, G.WYNIK_UZUPELNIENIA]
        assert len(s.student.received) == 1


async def test_unreadable_materials_end_the_order(session):
    broken = lambda msg: [
        msg.reply(P.INFORM, {"goal": "x", "materials": [{"bad": 1}]}, gaia_protocol=G.PRZEKAZANIE_CELU_I_MATERIALOW)
    ]
    async with session(student=[broken]) as s:
        s.order()
        assert (await s.result()).performative is P.FAILURE


@pytest.mark.parametrize("gaia", [G.ZADANIE_UZUPELNIENIA, G.ZLECENIE_UZUPELNIENIA_BAZY])
async def test_unreadable_content_is_refused(session, gaia):
    async with session() as s:
        s.send(gaia)
        assert [m.performative for m in await s.answers(1)] == [P.REFUSE]


@pytest.mark.parametrize("waiting_for", ["student", "reviewer"])
async def test_closing_the_session_interrupts_the_work(session, waiting_for):
    async with session() as s:  # nobody answers
        s.order() if waiting_for == "student" else s.request()
        partner = getattr(s, waiting_for)
        await wait_until(lambda: partner.received)

        s.send(G.ZAMKNIECIE_SESJI, performative=P.CANCEL)
        s.request()
        answers = await s.answers(2)
        assert [m.performative for m in answers] == [P.AGREE, P.REFUSE]  # no WynikUzupełnienia
        await assert_only_actors_run()


async def assert_only_actors_run():
    await asyncio.sleep(0)
    assert not [t for t in asyncio.all_tasks() if "_complete" in repr(t.get_coro())]


async def test_stopping_the_actor_sends_no_false_failure(session):
    async with session() as s:
        s.request()
        await wait_until(lambda: s.reviewer.received)
        s.send(G.WERDYKT)  # mail waiting in the mailbox delays shutdown()
        s.system.instance(RESEARCHER).request_stop()
        for _ in range(20):
            await asyncio.sleep(0)
        assert [m.performative for m in s.requester.received] == [P.AGREE]
        assert len(s.reviewer.received) == 1  # and no further material goes out


async def test_requests_are_completed_one_after_another(session):
    async with session(reviewer=[None, verdict(ACCEPT)], search=Search(1)) as s:
        s.request()
        s.request()
        await s.answers(2)
        await wait_until(lambda: s.reviewer.received)
        for _ in range(20):
            await asyncio.sleep(0.001)
        assert len(s.reviewer.received) == 1  # the second cycle waits for the first

        for answer in verdict(ACCEPT)(s.reviewer.received[0]):
            s.system.router.send(answer)
        answers = await s.answers(4)
        assert [m.performative for m in answers] == [P.AGREE, P.AGREE, P.INFORM, P.INFORM]


async def test_no_candidates_give_a_failure(session):
    async with session(search=EmptySearch()) as s:
        s.request()
        assert (await s.result()).performative is P.FAILURE


async def test_covered_goal_and_wider_search_work_as_in_the_direct_cycle(session, kb):
    search = Search(10)
    for material in search.found[:8]:
        KnowledgeBaseWriter(kb).add_fragment(
            Fragment(subject=SUBJECT, content="Residua", source=material.source, source_type=SourceType.EXTERNAL)
        )
    async with session(student=[goal("residua")], reviewer=[verdict(REJECT)] * 2, search=search) as s:
        s.order()
        result = await s.result()
        assert [m.content["material"]["id"] for m in s.reviewer.received] == ["ext-8", "ext-9"]
        assert (result.performative, result.content["already_covered"]) == (P.INFORM, True)


async def test_wider_search_keeps_the_least_promising_materials_at_the_end(session, kb):
    search = Search(9)
    *known, exercise, other, lecture = search.found
    for material in known:
        KnowledgeBaseWriter(kb).add_fragment(
            Fragment(subject=SUBJECT, content="Residua", source=material.source, source_type=SourceType.EXTERNAL)
        )
    search.search = lambda subject, query, *, limit: (
        [*known, exercise, other] if limit == 8 else [*known, lecture, exercise, other]
    )
    async with session(reviewer=[verdict(REJECT)] * 3, search=search) as s:
        s.request()
        await s.result()
        assert [m.content["material"]["id"] for m in s.reviewer.received] == [lecture.id, exercise.id, other.id]


async def test_configured_attempt_limit_is_used(session):
    async with session(reviewer=[verdict(REJECT)] * 4, max_attempts=1) as s:
        s.request()
        assert (await s.result()).content["attempts"] == 1


def slow_session(session, tool, what):
    """A session in which the search or the revision waits for ``tool``."""
    if what == "revision":
        llm = FakeLLM()
        revise = llm.handlers["RevisedMaterial"]
        llm.handlers["RevisedMaterial"] = lambda user: (tool.wait(), revise(user))[1]
        return session(reviewer=[verdict(REVISE), verdict(ACCEPT)], llm=llm)
    search = Search(1)
    find = search.search
    search.search = lambda *args, **kwargs: (tool.wait(), find(*args, **kwargs))[1]
    return session(reviewer=[verdict(ACCEPT)], search=search)


@pytest.mark.parametrize("what", ["search", "revision"])
async def test_slow_tools_do_not_block_other_actors(session, what):
    tool = SlowTool()
    async with slow_session(session, tool, what) as s:
        s.request()
        await wait_until(tool.started.is_set)
        tool.release.set()
        assert (await s.result()).performative is P.INFORM
    assert tool.released == [True]


@pytest.mark.parametrize("what", ["search", "revision"])
async def test_stop_during_a_slow_tool_ends_the_cycle(session, what):
    tool = SlowTool()
    async with slow_session(session, tool, what) as s:
        order = s.request()
        await wait_until(tool.started.is_set)
        sent = len(s.reviewer.received)
        s.system.instance(RESEARCHER).request_stop()
        await wait_until(lambda: s.system.dead_letters)  # the interrupted order is not lost silently
        tool.release.set()
        await asyncio.sleep(0.02)
        assert [d.message.reply_with for d in s.system.dead_letters] == [order.reply_with]
        assert [m.performative for m in s.requester.received] == [P.AGREE]
        assert len(s.reviewer.received) == sent


async def test_researcher_waits_after_a_failed_verification(session, monkeypatch):
    """The model of the Reviewer is overloaded: the next material must not follow at once."""
    pauses, sleep = [], asyncio.sleep

    async def record(seconds):
        if seconds >= 10:
            pauses.append(seconds)
        await sleep(0)

    monkeypatch.setattr("agentic_tutor.agents.researcher_actor.asyncio.sleep", record)
    failed = act(P.FAILURE)
    async with session(reviewer=[failed, failed, verdict(ACCEPT)], pauses=(10, 30)) as s:
        s.request()
        assert (await s.result()).performative is P.INFORM
    assert pauses == [10, 30]


async def test_revision_is_tried_again(session):
    tries = []

    def revise(user):
        tries.append(user)
        if len(tries) < 3:
            raise ConnectionError
        return RevisedMaterial(content="Poprawiony")

    llm = FakeLLM({"RevisedMaterial": revise})
    async with session(reviewer=[verdict(REVISE), verdict(ACCEPT)], llm=llm) as s:
        s.request()
        await s.result()
        assert s.reviewer.received[1].content["material"]["content"] == "Poprawiony"
