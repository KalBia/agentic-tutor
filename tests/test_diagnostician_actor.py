"""The Diagnostyk actor: interview, coverage of the gaps, hand-over to the Tutor."""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from conftest import SUBJECT, FakeLLM
from orchestrator_support import (
    Scripted,
    SlowTool,
    all_read,
    assert_no_leaked_tasks,
    record_time_limits,
    wait_until,
)

from agentic_tutor.acl import ACLMessage, InteractionProtocol, Performative
from agentic_tutor.acl import GaiaProtocol as G
from agentic_tutor.agents.diagnostician import DiagnosticianAgent, GapItem, GapList, InterviewPlan
from agentic_tutor.agents.diagnostician_actor import DiagnosticianActor
from agentic_tutor.ontology import Fragment, LearningGoal, SourceType, SupplementResult
from agentic_tutor.orchestrator import ActorSystem
from agentic_tutor.storage.knowledge_base import KnowledgeBaseWriter

pytestmark = pytest.mark.asyncio

P = Performative
NAME, SUPERVISOR = "Diagnostyk-s1", "Nadzorca-s1"
PARTNERS = {"student": "AgentStudenta-s1", "researcher": "Researcher-s1", "tutor": "Tutor-s1"}


def says(text):
    return lambda msg: [msg.reply(P.INFORM, {"answer": text})]


def refuses(msg):
    return [msg.reply(P.REFUSE)]


def supplement(success, *fragment_ids):
    result = SupplementResult(success=success, new_fragment_ids=list(fragment_ids)).model_dump(mode="json")
    act = P.INFORM if success else P.FAILURE
    return lambda msg: [msg.reply(P.AGREE), msg.reply(act, result, gaia_protocol=G.WYNIK_UZUPELNIENIA)]


def gaps(*topics):
    return lambda user: GapList(gaps=[GapItem(topic=topic) for topic in topics])


class Diagnosis:
    def __init__(self, system, partners):
        self.system, self.partners = system, partners

    def __getattr__(self, name):
        return self.partners[name].received

    def send(self, gaia, performative=P.REQUEST):
        self.system.router.send(
            ACLMessage(
                performative=performative,
                sender=SUPERVISOR,
                receiver=NAME,
                protocol=InteractionProtocol.FIPA_REQUEST,
                gaia_protocol=gaia,
                conversation_id="zlecenie",
                content={"subject": SUBJECT},
            )
        )

    async def result(self):
        """The final act of ZlecenieDiagnozy, and the gaps handed over to the Tutor."""
        await wait_until(lambda: len(self.supervisor) >= 2)
        await all_read(self.system, self.partners.values())
        agree, final = self.supervisor
        assert (agree.performative, agree.conversation_id) == (P.AGREE, final.conversation_id)
        return final, [gap for msg in self.tutor for gap in msg.content["gaps"]]


@pytest.fixture
def diagnosis(kb):
    KnowledgeBaseWriter(kb).add_fragment(
        Fragment(id="known", subject=SUBJECT, content="Twierdzenie o residuach", source="w.pdf",
                 source_type=SourceType.COURSE, topics=["residua"])
    )

    @asynccontextmanager
    async def start(student=(), researcher=(), max_questions=3, without=(), order=True, **handlers):
        llm = FakeLLM(handlers)
        agent = DiagnosticianAgent(
            "s1", llm, kb, max_questions=max_questions, max_gaps=5, coverage_min_score=0.5
        )
        async with ActorSystem() as system:
            scripts = {"student": student, "researcher": researcher, "tutor": ()}
            partners = {
                role: system.spawn(name, Scripted, scripts[role])
                for role, name in PARTNERS.items()
                if role not in without
            }
            partners["supervisor"] = system.spawn(SUPERVISOR, Scripted)
            system.spawn(
                NAME, DiagnosticianActor, agent, subject=SUBJECT, pauses=(0, 0),
                goal=LearningGoal(subject=SUBJECT, description="twierdzenie o residuach"), **PARTNERS,
            )
            d = Diagnosis(system, partners)
            d.llm = llm
            if order:
                d.send(G.ZLECENIE_DIAGNOZY)
            yield d
            assert system.restarts(NAME) == 0 and system.dead_letters == []
        await assert_no_leaked_tasks()

    return start


async def test_interview_and_covered_gap(diagnosis, kb):
    kb.remember_goal(SUBJECT, "szeregi Fouriera")  # by another session of the subject
    async with diagnosis([says("współczynnik"), says("2πi")], GapList=gaps("residua")) as d:
        final, handed_over = await d.result()
        assert (final.performative, final.gaia_protocol) == (P.INFORM, G.ZLECENIE_DIAGNOZY)
        assert [m.performative for m in d.student] == [P.QUERY_REF] * 2
        assert len({m.conversation_id for m in d.student}) == 2
        (gap,) = handed_over
        assert (gap["topic"], gap["state"], gap["fragment_ids"]) == ("residua", "otwarta", ["known"])
        assert d.researcher == []  # żądanieUzupełnienia(l) ⇒ pokrycie(l, BWB) = ∅
    prompts = dict(d.llm.calls)
    assert all("twierdzenie o residuach" in prompts[name] for name in ("InterviewPlan", "GapList"))
    assert "Twierdzenie o residuach" in prompts["InterviewPlan"]  # questions come from BWB
    assert "współczynnik" in prompts["GapList"] and "2πi" in prompts["GapList"]
    assert prompts["GapList"].count("Odpowiedź częściowo poprawna.") == 2  # AnalizaOdpowiedzi


async def test_gaps_without_coverage_are_supplemented_before_teaching(diagnosis):
    topics = gaps("szereg Laurenta", "biegun")
    answers = [supplement(True, "frag-new"), supplement(False)]
    async with diagnosis(researcher=answers, max_questions=0, GapList=topics) as d:
        _, (first, second) = await d.result()
        assert (first["state"], first["fragment_ids"]) == ("otwarta", ["frag-new"])
        assert second["state"] == "niepokryta"
        assert [m.content["topic"] for m in d.researcher] == ["szereg Laurenta", "biegun"]
        assert d.researcher[0].content["gap_id"] == first["id"]
        assert d.student == []


async def test_gap_is_covered_also_through_its_description(diagnosis):
    found = GapList(gaps=[GapItem(topic="całki", description="twierdzenie o residuach")])
    async with diagnosis(max_questions=0, GapList=lambda user: found) as d:
        _, (gap,) = await d.result()
        assert gap["fragment_ids"] == ["known"] and d.researcher == []


async def test_tutor_gets_what_the_interview_showed(diagnosis):
    found = GapList(gaps=[GapItem(topic="twierdzenie o residuach", evidence="Nie umiał policzyć całki.")])
    async with diagnosis([says("nie wiem")] * 3, GapList=lambda user: found) as d:
        _, (gap,) = await d.result()
    assert gap["evidence"] == "Nie umiał policzyć całki."


async def test_neither_a_person_nor_a_supplement_has_a_time_limit(diagnosis, monkeypatch):
    limits = record_time_limits(monkeypatch)
    async with diagnosis([says("a"), says("b")], [supplement(False)], GapList=gaps("biegun")) as d:
        await d.result()
    assert limits == {G.WYWIAD_DIAGNOSTYCZNY: None, G.ZADANIE_UZUPELNIENIA: None}


@pytest.mark.parametrize("questions, answers", [(0, []), (3, [refuses, says(" ")])])
async def test_without_any_answer_the_goal_itself_is_a_gap(diagnosis, questions, answers):
    async with diagnosis(answers, max_questions=questions, GapList=gaps()) as d:
        _, handed_over = await d.result()
        assert [gap["topic"] for gap in handed_over] == ["twierdzenie o residuach"]
        assert d.llm.count("AnswerAnalysis") == 0


async def test_student_without_gaps_gets_an_empty_list(diagnosis):
    async with diagnosis([says("a"), says("b")], GapList=gaps()) as d:
        final, handed_over = await d.result()
        assert final.performative is P.INFORM and handed_over == []
        assert len(d.tutor) == 1  # the Tutor reports the scope as mastered


def broken(user):
    raise RuntimeError


@pytest.mark.parametrize("schema", ["InterviewPlan", "AnswerAnalysis", "GapList"])
async def test_lasting_model_failure_is_reported_and_no_list_is_handed_over(diagnosis, schema):
    async with diagnosis([says("a"), says("b")], **{schema: broken}) as d:
        final, _ = await d.result()
        assert final.performative is P.FAILURE and d.tutor == []
        assert d.llm.count(schema) == 3


@pytest.mark.parametrize("researcher, without", [([refuses], ()), ((), ["researcher"])])
async def test_request_nobody_takes_is_a_failure_and_not_an_uncovered_gap(diagnosis, researcher, without):
    async with diagnosis(researcher=researcher, without=without, max_questions=0, GapList=gaps("biegun")) as d:
        final, _ = await d.result()
        assert final.performative is P.FAILURE and d.tutor == []
        d.system.dead_letters.clear()


async def test_message_of_another_role_is_not_lost_silently(diagnosis):
    async with diagnosis(order=False) as d:
        d.send(G.PYTANIE)
        await wait_until(lambda: d.system.dead_letters)
        d.system.dead_letters.clear()


async def test_list_that_does_not_reach_the_tutor_is_a_failure(diagnosis):
    async with diagnosis(without=["tutor"], max_questions=0, GapList=gaps("residua")) as d:
        await wait_until(lambda: len(d.supervisor) == 2)
        assert d.supervisor[-1].performative is P.FAILURE  # otherwise the Nadzorca waits for the Tutor
        d.system.dead_letters.clear()


@pytest.mark.parametrize("waiting_for", ["student", "researcher"])
async def test_closing_the_session_interrupts_the_diagnosis(diagnosis, waiting_for):
    questions = 3 if waiting_for == "student" else 0
    async with diagnosis(max_questions=questions, GapList=gaps("biegun")) as d:
        await wait_until(lambda: d.partners[waiting_for].received)
        question = d.partners[waiting_for].received[0]
        d.send(G.ZAMKNIECIE_SESJI, P.CANCEL)
        d.system.router.send(question.reply(P.INFORM, {"answer": "za późno"}))
        d.send(G.ZLECENIE_DIAGNOZY)
        await wait_until(lambda: len(d.supervisor) == 2)
        assert [m.performative for m in d.supervisor] == [P.AGREE, P.REFUSE]
        assert d.tutor == [] and len(d.partners[waiting_for].received) == 1


async def test_slow_model_does_not_block_other_actors(diagnosis):
    tool = SlowTool()

    def slow(answer):
        return lambda user: (tool.wait(), answer)[1]

    plan, found = slow(InterviewPlan(questions=[])), slow(GapList(gaps=[GapItem(topic="residua")]))
    async with diagnosis(InterviewPlan=plan, GapList=found) as d:
        await wait_until(tool.started.is_set)
        tool.release.set()
        await d.result()
    assert tool.released == [True, True]
