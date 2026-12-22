"""AgentStudenta of the web page: translation in both directions and what the student may not do."""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from conftest import SUBJECT
from orchestrator_support import Scripted, act, assert_no_leaked_tasks, wait_until

from agentic_tutor.acl import ACLMessage, InteractionProtocol, Performative
from agentic_tutor.acl import GaiaProtocol as G
from agentic_tutor.agents.tutor import NO_ANSWER_REASON, NO_COVERAGE_REASON, STEP_LIMIT_REASON
from agentic_tutor.api import protocol as p
from agentic_tutor.api.student import RejectedError, StudentActor
from agentic_tutor.ontology import Material, Mode, SourceType
from agentic_tutor.orchestrator import ActorSystem

pytestmark = pytest.mark.asyncio

P = Performative
STUDENT = "AgentStudenta-s1"
FILE = Material(title="w", content="Residuum", source="wykład.md#1", source_type=SourceType.COURSE)


class Session:
    """The student's actor among agents that say only what the test tells them to."""

    def __init__(self, system, new=True):
        self.system, self.page = system, []
        self.agents = {name: system.spawn(name, Scripted) for name in ("Nadzorca", "Tutor", "Diagnostyk", "Reviewer")}
        self.student = system.spawn(
            STUDENT, StudentActor, session_id="s1", supervisor="Nadzorca", tutor="Tutor", reviewer="Reviewer",
            new=new, goal="residua", materials=[FILE], emit=self.page.append,
        )  # fmt: skip

    def say(self, sender, gaia, content=None, performative=P.INFORM, **fields):
        msg = ACLMessage(
            performative=performative, sender=sender, receiver=STUDENT, gaia_protocol=gaia,
            protocol=InteractionProtocol.SINGLE, conversation_id="c", content=content or {}, **fields,
        )  # fmt: skip
        self.system.router.send(msg)
        return msg

    async def shown(self, count=1):
        await wait_until(lambda: len(self.page) >= count)
        assert len(self.page) == count
        return self.page[-1]

    async def got(self, agent, gaia):
        def found():
            return [m for m in self.agents[agent].received if m.gaia_protocol is gaia]

        await wait_until(found)
        return found()[-1]

    async def choose(self, mode):
        self.say("Nadzorca", G.WYBOR_TRYBU, performative=P.QUERY_REF)
        self.student.choose_mode((await self.shown()).id, mode)
        self.page.clear()

    async def step(self):
        self.say("Tutor", G.KROK_NAUKI, {"step": "Krok.", "sources": ["[frag-1] wykład.md#1"]})
        await self.shown()
        self.page.clear()


@pytest.fixture
def session():
    @asynccontextmanager
    async def start(**options):
        async with ActorSystem() as system:
            yield Session(system, **options)
            assert system.dead_letters == []
        await assert_no_leaked_tasks()

    return start


def rejected(call, *args):
    with pytest.raises(RejectedError) as info:
        call(*args)
    return info.value.error.reason


@pytest.mark.parametrize("new", [True, False])
async def test_start_says_whether_the_session_is_new(session, new):
    async with session(new=new) as s:
        assert (await s.got("Nadzorca", G.START_SESJI)).content == {"new_session": new}


async def test_goal_and_materials_are_handed_over_without_asking_the_page(session):
    async with session() as s:
        query = s.say("Tutor", G.PROSBA_O_MATERIALY, performative=P.QUERY_REF)
        answer = await s.got("Tutor", G.PRZEKAZANIE_CELU_I_MATERIALOW)
        assert answer.in_reply_to == query.reply_with
        assert answer.content["goal"] == "residua"
        assert Material.model_validate(answer.content["materials"][0]) == FILE
        assert s.page == []


async def test_interview_is_answered_once_and_not_knowing_is_a_refusal(session):
    async with session() as s:
        question = {"question": "Czym jest residuum?", "number": 1, "of": 2}
        query = s.say("Diagnostyk", G.WYWIAD_DIAGNOSTYCZNY, question, P.QUERY_REF)
        shown = await s.shown()
        assert (shown.text, shown.number, shown.of) == ("Czym jest residuum?", 1, 2)
        s.student.answer(shown.id, None)
        answer = await s.got("Diagnostyk", G.WYWIAD_DIAGNOSTYCZNY)
        assert (answer.performative, answer.in_reply_to, answer.content) == (P.REFUSE, query.reply_with, {})
        assert rejected(s.student.answer, shown.id, "jednak wiem") == "not_open"


async def test_answer_and_mode_cannot_be_mixed_up(session):
    async with session() as s:
        s.say("Nadzorca", G.WYBOR_TRYBU, performative=P.QUERY_REF)
        mode = await s.shown()
        assert rejected(s.student.answer, mode.id, "TUT") == "not_open"
        s.say("Tutor", G.KONTROLA_ZROZUMIENIA, {"question": "?"}, P.QUERY_REF)
        control = await s.shown(2)
        assert rejected(s.student.choose_mode, control.id, "TUT") == "not_open"
        s.student.choose_mode(mode.id, "TUT")
        assert (await s.got("Nadzorca", G.WYBOR_TRYBU)).content == {"mode": "TUT"}


async def test_question_repeated_by_a_restarted_agent_is_shown_once(session):
    async with session() as s:
        for _ in range(2):
            s.say("Nadzorca", G.WYBOR_TRYBU, performative=P.QUERY_REF, reply_with="q1")
        s.say("Tutor", G.KROK_NAUKI, {"step": "x", "sources": []})
        await s.shown(2)
        assert [m.type for m in s.page] == ["mode_query", "learning_step"]


async def test_step_question_and_feedback(session):
    async with session() as s:
        s.say("Tutor", G.KROK_NAUKI, {"step": "Krok.", "sources": ["[frag-1] wykład [2].md#1", "[frag-2] https://x.pl/a"]})
        s.say("Tutor", G.KONTROLA_ZROZUMIENIA, {"question": "Ile?"}, P.QUERY_REF)
        s.say("Tutor", G.KONTROLA_ZROZUMIENIA, {"decision": "pogłębienie", "feedback": "Prawie."})
        await s.shown(3)
        step, control, feedback = s.page
        assert [(x.id, x.source) for x in step.sources] == [("frag-1", "wykład [2].md#1"), ("frag-2", "https://x.pl/a")]
        assert (control.type, control.text) == ("control_question", "Ile?")
        assert (feedback.decision.value, feedback.text) == ("pogłębienie", "Prawie.")


@pytest.mark.parametrize(
    ("sender", "reason", "cause"),
    [("Tutor", NO_COVERAGE_REASON, "no_materials"), ("Tutor", STEP_LIMIT_REASON, "step_limit"), ("Nadzorca", "", "goal")],
)
async def test_gap_says_why(session, sender, reason, cause):
    async with session() as s:
        s.say(sender, G.KOMUNIKAT_LUKI, {"topic": "szereg", "reason": reason})
        assert await s.shown() == p.Gap(topic="szereg", cause=cause)


async def test_questions_are_only_for_the_question_mode(session):
    async with session() as s:
        assert rejected(s.student.ask_question, "q", "?") == "wrong_mode"
        await s.choose("TUT")
        assert rejected(s.student.ask_question, "q", "?") == "wrong_mode"


@pytest.mark.parametrize(
    ("performative", "gaia", "content", "expected"),
    [
        (P.INFORM, G.ODPOWIEDZ, {"answer": "Tak.", "sources": ["[f] a.md#1"]},
         p.AnswerShown(id="q7", text="Tak.", sources=[p.Source(id="f", source="a.md#1")])),
        (P.FAILURE, G.ODPOWIEDZ, {"error": "RateLimitError"}, p.QuestionFailed(id="q7")),
        (P.REFUSE, G.PYTANIE, {"reason": "puste pytanie"}, p.QuestionFailed(id="q7")),
        (P.FAILURE, G.KOMUNIKAT_LUKI, {"topic": "biegun?", "reason": NO_ANSWER_REASON},
         p.Gap(topic="biegun?", cause="question", id="q7")),
    ],
)  # fmt: skip
async def test_every_outcome_of_a_question_names_it(session, performative, gaia, content, expected):
    async with session() as s:
        await s.choose("MUT")
        s.agents["Tutor"].script = [lambda m: [m.reply(performative, content, gaia_protocol=gaia)]]
        s.student.ask_question("q7", "biegun?")
        assert await s.shown() == expected


@pytest.mark.parametrize(
    ("performative", "content", "outcome"),
    [
        (P.INFORM, {"outcome": "wycofany", "justification": "Zły znak."}, "withdrawn"),
        (P.INFORM, {"outcome": "utrzymany", "justification": "Jest dobrze."}, "kept"),
        (P.FAILURE, {"error": "TimeoutError"}, "failed"),
    ],
)
async def test_result_of_a_report(session, performative, content, outcome):
    async with session() as s:
        await s.step()
        result = G.WYNIK_PONOWNEJ_WERYFIKACJI
        s.agents["Reviewer"].script = [
            lambda m: [m.reply(P.AGREE), m.reply(performative, content, gaia_protocol=result)]
        ]
        s.student.report("frag-1", "zły znak")
        text = content.get("justification", "")
        assert await s.shown() == p.InconsistencyResult(fragment_id="frag-1", outcome=outcome, text=text)
        request = await s.got("Reviewer", G.ZGLOSZENIE_NIESPOJNOSCI)
        assert request.content == {"fragment_id": "frag-1", "description": "zły znak"}


async def test_refused_report(session):
    async with session() as s:
        await s.step()
        s.agents["Reviewer"].script = [act(P.REFUSE)]
        s.student.report("frag-1", "zły znak")
        assert (await s.shown()).outcome == "refused"


async def test_only_a_shown_source_can_be_reported(session):
    async with session() as s:
        await s.step()
        assert rejected(s.student.report, "frag-2", "zły znak") == "source_not_shown"
        assert s.agents["Reviewer"].received == []


async def test_what_cannot_be_delivered_does_not_leave_the_page_waiting():
    page = []
    async with ActorSystem() as system:
        system.spawn("Nadzorca", Scripted)
        student = system.spawn(
            STUDENT, StudentActor, session_id="s1", supervisor="Nadzorca", tutor="Tutor", reviewer=f"Reviewer-{SUBJECT}",
            new=True, goal="g", materials=[], emit=page.append,
        )  # fmt: skip
        student.mode, student._shown = Mode.MUT, {"frag-1"}
        student.ask_question("q", "?")
        student.report("frag-1", "zły znak")
        assert page == [p.QuestionFailed(id="q"), p.InconsistencyResult(fragment_id="frag-1", outcome="failed")]


async def test_end_requested_at_once_comes_after_the_start(session):
    async with session() as s:
        s.student.end()
        s.student.end()
        end = await s.got("Nadzorca", G.ZAKONCZENIE_SESJI)
        start, *rest = s.agents["Nadzorca"].received
        assert start.gaia_protocol is G.START_SESJI and rest == [end]
        assert (end.performative, end.conversation_id) == (P.CANCEL, start.conversation_id)


async def test_session_is_ended_once(session):
    async with session() as s:
        await s.got("Nadzorca", G.START_SESJI)
        s.student.end()
        s.student.end()
        s.say("Tutor", G.PROSBA_O_MATERIALY, performative=P.QUERY_REF)
        await s.got("Tutor", G.PRZEKAZANIE_CELU_I_MATERIALOW)
        ends = [m for m in s.agents["Nadzorca"].received if m.gaia_protocol is G.ZAKONCZENIE_SESJI]
        assert len(ends) == 1


async def test_nothing_can_be_done_once_the_session_is_ending(session):
    async with session() as s:
        await s.choose("MUT")
        await s.step()
        s.say("Tutor", G.KONTROLA_ZROZUMIENIA, {"question": "?"}, P.QUERY_REF)
        control = await s.shown()
        s.student.end()
        assert rejected(s.student.answer, control.id, "x") == "session_ending"
        assert rejected(s.student.report, "frag-1", "x") == "session_ending"
        assert rejected(s.student.ask_question, "q", "x") == "session_ending"
        s.say("Nadzorca", G.ZAMKNIECIE_SESJI, {"termination": "neutralne", "message": "x"})
        assert await s.shown(2) == p.SessionClosed(termination="neutralne")


async def test_technical_reason_of_the_end_reaches_the_page(session):
    async with session() as s:
        s.say("Nadzorca", G.ZAMKNIECIE_SESJI, {"termination": "porażka", "reason": "RateLimitError"}, P.FAILURE)
        assert await s.shown() == p.SessionClosed(termination="porażka", error="RateLimitError")
        assert rejected(s.student.report, "frag-1", "x") == "session_ending"
