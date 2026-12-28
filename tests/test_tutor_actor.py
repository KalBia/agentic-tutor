"""The Tutor actor: NAUCZYCIEL step by step, MENTOR question by question, and its rules."""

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
from agentic_tutor.agents.tutor import AnswerDraft, DecisionDraft, StepDraft, TutorAgent
from agentic_tutor.agents.tutor_actor import TutorActor
from agentic_tutor.ontology import Fragment, Gap, GapState, SourceType, SupplementResult
from agentic_tutor.orchestrator import ActorSystem
from agentic_tutor.storage.knowledge_base import KnowledgeBaseWriter
from agentic_tutor.tools.calculations import Equality

pytestmark = pytest.mark.asyncio

P = Performative
NAME = "Tutor-s1"
PARTNERS = {"student": "AgentStudenta-s1", "researcher": "Researcher-s1", "supervisor": "Nadzorca-s1"}


class Student(Scripted):
    """Answers every control question with the next text of its script ("" by default)."""

    async def handle(self, msg):
        self.received.append(msg)
        if msg.performative is P.QUERY_REF:
            text = self.script.pop(0) if self.script else ""
            if text is not None:
                self.tell(msg.sender, msg.reply(*((P.REFUSE,) if text == "refuse" else (P.INFORM, {"answer": text}))))


class Lesson:
    def __init__(self, system, kb, llm, partners):
        self.system, self.kb, self.llm, self.partners = system, kb, llm, partners

    def __getattr__(self, name):
        return self.partners[name].received

    def send(self, gaia, performative, content=None, sender="Diagnostyk-s1"):
        msg = ACLMessage(
            performative=performative,
            sender=sender,
            receiver=NAME,
            protocol=InteractionProtocol.FIPA_REQUEST,
            gaia_protocol=gaia,
            conversation_id=f"c-{gaia.value}",
            content=content or {},
        )
        self.system.router.send(msg)
        return msg

    def teach(self, *gaps):
        content = {"gaps": [gap.model_dump(mode="json") for gap in gaps]}
        self.send(G.PRZEKAZANIE_LISTY_LUK, P.INFORM, content)

    def open_questions(self):
        return self.send(G.ZLECENIE_TRYBU_PYTAN, P.REQUEST, sender=PARTNERS["supervisor"])

    def ask(self, question):
        return self.send(G.PYTANIE, P.QUERY_REF, {"question": question}, PARTNERS["student"])

    def told(self, gaia):
        return [m for m in self.student if m.gaia_protocol is gaia]

    async def scope(self):
        """ZgłoszenieOpanowaniaZakresu."""
        await wait_until(lambda: self.supervisor)
        await all_read(self.system, self.partners.values())
        (msg,) = self.supervisor
        assert msg.gaia_protocol is G.ZGLOSZENIE_OPANOWANIA_ZAKRESU
        return msg

    async def replies(self, count):
        """Everything the student got in reply to its questions."""
        await wait_until(lambda: len([m for m in self.student if m.in_reply_to]) >= count)
        return [m for m in self.student if m.in_reply_to]


def add(kb, content="Twierdzenie o residuach", **fields):
    values = {"source": "w.pdf", "source_type": SourceType.COURSE, "topics": [], **fields}
    return KnowledgeBaseWriter(kb).add_fragment(Fragment(subject=SUBJECT, content=content, **values))


def supplement(kb, *contents):
    """A Researcher whose cycle ends with these new fragments; without any, with a failure."""

    def answer(msg):
        ids = [add(kb, content).id for content in contents]
        result = SupplementResult(success=bool(ids), new_fragment_ids=ids).model_dump(mode="json")
        act = P.INFORM if ids else P.FAILURE
        return [msg.reply(P.AGREE), msg.reply(act, result, gaia_protocol=G.WYNIK_UZUPELNIENIA)]

    return answer


@pytest.fixture
def lesson(kb):
    @asynccontextmanager
    async def start(answers=(), researcher=(), max_steps=3, find_refuted=lambda equalities: [], **handlers):
        llm = FakeLLM(handlers)
        async with ActorSystem() as system:
            partners = {
                "student": system.spawn(PARTNERS["student"], Student, answers),
                "researcher": system.spawn(PARTNERS["researcher"], Scripted, researcher),
                "supervisor": system.spawn(PARTNERS["supervisor"], Scripted),
            }
            agent = TutorAgent("s1", llm, kb, coverage_min_score=0.5, find_refuted=find_refuted)
            system.spawn(NAME, TutorActor, agent, subject=SUBJECT, max_steps=max_steps, pauses=(0, 0), **PARTNERS)
            yield Lesson(system, kb, llm, partners)
            assert system.restarts(NAME) == 0 and system.dead_letters == []
        await assert_no_leaked_tasks()

    return start


def decides(*decisions):
    left = list(decisions)
    return lambda user: DecisionDraft(correct=True, decision=left.pop(0) if len(left) > 1 else left[0], feedback="Uwaga.")


def broken(user):
    raise RuntimeError


# -- NAUCZYCIEL --------------------------------------------------------------


async def test_a_gap_is_taught_until_the_control_answer_confirms_it(lesson, kb):
    fragment = add(kb)
    async with lesson(["źle", "dobrze"]) as s:
        s.teach(Gap(topic="residua"))
        scope = await s.scope()
        assert (scope.performative, scope.content["gaps"]) == (P.INFORM, {"residua": "opanowana"})
        assert [(m.gaia_protocol, m.performative) for m in s.student] == [
            (G.KROK_NAUKI, P.INFORM), (G.KONTROLA_ZROZUMIENIA, P.QUERY_REF), (G.KONTROLA_ZROZUMIENIA, P.INFORM)
        ] * 2  # fmt: skip
        step, query, feedback = s.student[:3]
        assert step.content["sources"] == [fragment.citation()]
        assert step.conversation_id == query.conversation_id == feedback.conversation_id
        assert (feedback.sender, feedback.receiver, feedback.in_reply_to) == (NAME, PARTNERS["student"], None)
        assert feedback.content == {"decision": "powtórzenie", "feedback": "ok"}
        assert s.researcher == []


@pytest.mark.parametrize("decision", ["powtórzenie", "pogłębienie"])
async def test_every_decision_counts_towards_the_step_limit(lesson, kb, decision):
    add(kb)
    async with lesson(["a"] * 9, DecisionDraft=decides(decision)) as s:
        s.teach(Gap(topic="residua"), Gap(topic="twierdzenie"))
        scope = await s.scope()
        assert set(scope.content["gaps"].values()) == {"niepokryta"}
        assert len(s.told(G.KROK_NAUKI)) == 2 * 3
        assert [m.content["topic"] for m in s.told(G.KOMUNIKAT_LUKI)] == ["residua", "twierdzenie"]
        assert all("limicie" in m.content["reason"] for m in s.told(G.KOMUNIKAT_LUKI))


async def test_gap_may_be_mastered_in_the_last_step(lesson, kb):
    add(kb)
    decisions = decides("powtórzenie", "powtórzenie", "opanowana")
    async with lesson(["a"] * 3, max_steps=3, DecisionDraft=decisions) as s:
        s.teach(Gap(topic="residua"))
        assert (await s.scope()).content["gaps"] == {"residua": "opanowana"}
        assert s.told(G.KOMUNIKAT_LUKI) == []


async def test_next_step_depends_on_the_last_decision(lesson, kb):
    add(kb)
    decisions = decides("powtórzenie", "pogłębienie", "opanowana")
    async with lesson(["a"] * 3, DecisionDraft=decisions) as s:
        s.teach(Gap(topic="residua"))
        await s.scope()
        prompts = [user for name, user in s.llm.calls if name == "StepDraft"]
    assert ["introduce" in prompts[0], "again" in prompts[1], "deeper" in prompts[2]] == [True] * 3


def task(result, content="Przykład."):
    return StepDraft(
        content=content,
        example=[f"1/3 + 1/2 = {result}"],
        control_question="Oblicz 1/3 + 1/2.",
        expected_answer=result,
        equalities=[Equality(left="1/3 + 1/2", right=result)],
    )


def prompts(lesson, schema):
    return [user for name, user in lesson.llm.calls if name == schema]


async def test_expected_answer_is_for_the_judge_and_not_for_the_student(lesson, kb):
    add(kb)
    draft = task("tajne 5/6").model_copy(update={"example": []})
    async with lesson(["5/6"], StepDraft=lambda user: draft) as s:
        s.teach(Gap(topic="residua"))
        await s.scope()
        assert "tajne 5/6" in prompts(s, "DecisionDraft")[0]
        assert not [m for m in s.student if "tajne" in str(m.content)]


@pytest.mark.parametrize("example", [["$$2x = 6$$", " ", "- 2x + 6 = 0"], ["- $2x = 6$", "- - 2x + 6 = 0"]])
async def test_worked_example_is_a_list_under_the_explanation(lesson, kb, example):
    add(kb)
    draft = StepDraft(content="Metoda.", example=example, control_question="?")
    async with lesson(["dobrze"], StepDraft=lambda user: draft) as s:
        s.teach(Gap(topic="residua"))
        await s.scope()
        assert s.told(G.KROK_NAUKI)[0].content["step"] == "Metoda.\n\n- $2x = 6$\n- - 2x + 6 = 0"


async def test_gap_is_not_mastered_by_a_wrong_answer(lesson, kb):
    add(kb)
    verdicts = [DecisionDraft(correct=ok, decision="opanowana", feedback="") for ok in (False, True)]
    async with lesson(["2/5", "5/6"], DecisionDraft=lambda user: verdicts.pop(0)) as s:
        s.teach(Gap(topic="residua"))
        await s.scope()
        told = [m.content["decision"] for m in s.told(G.KONTROLA_ZROZUMIENIA) if "decision" in m.content]
    assert told == ["powtórzenie", "opanowana"]


@pytest.mark.parametrize(
    "second, step, expected",
    [("5/6", "Drugi.\n\n- 1/3 + 1/2 = 5/6", "5/6"), ("3/5", "Drugi.", "unknown"), (None, "Pierwszy.", "unknown")],
    ids=["corrected", "still wrong", "model failure"],
)
async def test_step_with_a_wrong_calculation_is_written_once_more(lesson, kb, second, step, expected):
    add(kb)
    drafts = [task("2/5", "Pierwszy."), second and task(second, "Drugi.")]
    refuted = lambda equalities: [e for e in equalities if e.right != "5/6"]
    async with lesson(["5/6"], find_refuted=refuted, StepDraft=lambda user: drafts.pop(0) or broken(user)) as s:
        s.teach(Gap(topic="residua"))
        await s.scope()
        assert "1/3 + 1/2 = 2/5" in prompts(s, "StepDraft")[1]
        assert [m.content["step"] for m in s.told(G.KROK_NAUKI)] == [step]
        # A result that is still doubtful is not taught and does not decide about the student.
        assert expected in prompts(s, "DecisionDraft")[0].split("Expected answer:")[1]


async def test_step_in_modular_arithmetic_is_not_rewritten(lesson, kb):
    add(kb)
    draft = task("2", "Liczymy modulo 5.")
    async with lesson(["dobrze"], find_refuted=lambda equalities: equalities, StepDraft=lambda user: draft) as s:
        s.teach(Gap(topic="residua"))
        await s.scope()
        assert len(prompts(s, "StepDraft")) == 1


async def test_next_steps_know_the_interview_and_the_earlier_steps(lesson, kb):
    add(kb, "residua i bieguny")
    async with lesson(["moja odpowiedź", "dobrze"], DecisionDraft=decides("opanowana")) as s:
        s.teach(Gap(topic="residua", evidence="Nie umiał dodać 1/4 i 1/2."), Gap(topic="bieguny"))
        await s.scope()
        first, second = prompts(s, "StepDraft")
    assert "Nie umiał dodać 1/4 i 1/2." in first and "moja odpowiedź" not in first
    assert all(text in second for text in ("Ile wynosi Res?", "moja odpowiedź", "opanowana"))


async def test_repeated_step_does_not_go_back_to_the_interview(lesson, kb):
    add(kb)
    async with lesson(["źle", "dobrze"], DecisionDraft=decides("powtórzenie", "opanowana")) as s:
        s.teach(Gap(topic="residua", evidence="Nie umiał dodać 1/4 i 1/2."))
        await s.scope()
        first, second = prompts(s, "StepDraft")
    assert "1/4" in first and "1/4" not in second and "other data" in second


@pytest.mark.parametrize("answer", ["", "refuse"])
async def test_no_answer_means_repetition_without_asking_the_model(lesson, kb, answer):
    add(kb)
    async with lesson([answer, "dobrze"]) as s:
        s.teach(Gap(topic="residua"))
        await s.scope()
        assert s.told(G.KONTROLA_ZROZUMIENIA)[1].content["decision"] == "powtórzenie"
        assert s.llm.count("DecisionDraft") == 1


async def test_uncovered_gaps_are_announced_once_and_skipped(lesson, kb):
    add(kb)
    async with lesson(["dobrze"]) as s:
        s.teach(Gap(topic="biegun", state=GapState.UNCOVERED), Gap(topic="residua"))
        scope = await s.scope()
        assert scope.content["gaps"] == {"biegun": "niepokryta", "residua": "opanowana"}
        assert [m.gaia_protocol for m in s.student[:2]] == [G.KOMUNIKAT_LUKI, G.KROK_NAUKI]
        assert len(s.told(G.KOMUNIKAT_LUKI)) == 1 and s.researcher == []


async def test_gap_that_lost_its_fragments_is_supplemented(lesson, kb):
    lost = add(kb)
    KnowledgeBaseWriter(kb).withdraw(lost.id)
    async with lesson(["dobrze"], [supplement(kb, "Nowy materiał bez słów kluczowych")]) as s:
        gap = Gap(topic="residua", fragment_ids=[lost.id])
        s.teach(gap)
        await s.scope()
        (request,) = s.researcher
        assert (request.content["topic"], request.content["gap_id"]) == ("residua", gap.id)
        assert request.content["goal"] == ""  # the Tutor may not read celNauki
        (step,) = s.told(G.KROK_NAUKI)
        assert lost.id not in step.content["sources"][0]


async def test_failed_supplement_ends_the_gap_not_the_session(lesson, kb):
    add(kb)
    async with lesson(["dobrze"], [supplement(kb)]) as s:
        s.teach(Gap(topic="biegun"), Gap(topic="residua"))
        scope = await s.scope()
        assert scope.content["gaps"] == {"biegun": "niepokryta", "residua": "opanowana"}
        (announced,) = s.told(G.KOMUNIKAT_LUKI)
        assert (announced.performative, announced.content["topic"]) == (P.INFORM, "biegun")


async def test_step_from_a_fragment_withdrawn_in_the_meantime_is_not_sent(lesson, kb):
    bad, good = add(kb, "Residua źle"), add(kb, "Residua dobrze")

    def write(user):
        if kb.get(bad.id).status.value == "zaakceptowany":
            KnowledgeBaseWriter(kb).withdraw(bad.id)
        return StepDraft(content="Z błędnym." if bad.id in user else "Bez.", control_question="?")

    async with lesson(["dobrze"], StepDraft=write) as s:
        s.teach(Gap(topic="residua"))
        await s.scope()
        (step,) = s.told(G.KROK_NAUKI)
        assert (step.content["step"], step.content["sources"]) == ("Bez.", [good.citation()])


async def test_empty_gap_list_is_reported_as_mastered(lesson):
    async with lesson() as s:
        s.teach()
        assert (await s.scope()).performative is P.INFORM
        assert s.student == []


@pytest.mark.parametrize("schema", ["StepDraft", "DecisionDraft"])
async def test_lasting_model_failure_in_teaching_is_reported_to_the_supervisor(lesson, kb, schema):
    add(kb)
    async with lesson(["a"], **{schema: broken}) as s:
        s.teach(Gap(topic="residua"))
        assert (await s.scope()).performative is P.FAILURE
        assert s.llm.count(schema) == 3 and s.told(G.KOMUNIKAT_LUKI) == []


async def test_unreadable_gap_list_is_reported(lesson):
    async with lesson() as s:
        s.send(G.PRZEKAZANIE_LISTY_LUK, P.INFORM, {"gaps": [{"bad": 1}]})
        assert (await s.scope()).performative is P.FAILURE


# -- MENTOR ------------------------------------------------------------------


async def test_question_is_answered_from_accepted_fragments_with_sources(lesson, kb):
    fragment = add(kb)
    async with lesson() as s:
        order = s.open_questions()
        question = s.ask("Czym są residua?")
        (answer,) = await s.replies(1)
        assert (answer.performative, answer.gaia_protocol) == (P.INFORM, G.ODPOWIEDZ)
        assert (answer.in_reply_to, answer.conversation_id) == (question.reply_with, question.conversation_id)
        assert answer.content["sources"] == [fragment.citation()]
        (agree,) = s.supervisor
        assert (agree.performative, agree.in_reply_to) == (P.AGREE, order.reply_with)
        assert s.researcher == []


async def test_uncovered_question_is_supplemented_or_ends_with_a_gap_message(lesson, kb):
    async with lesson(researcher=[supplement(kb, "Zupełnie inne słowa"), supplement(kb)]) as s:
        s.open_questions()
        s.ask("Co to jest biegun?")
        s.ask("Kto wygrał mundial?")
        answer, gap = await s.replies(2)
        assert (answer.gaia_protocol, len(answer.content["sources"])) == (G.ODPOWIEDZ, 1)
        assert (gap.gaia_protocol, gap.performative) == (G.KOMUNIKAT_LUKI, P.FAILURE)
        assert gap.content["topic"] == "Kto wygrał mundial?"
        assert [m.content["question"] for m in s.researcher] == ["Co to jest biegun?", "Kto wygrał mundial?"]


async def test_fragments_that_do_not_answer_the_question_lead_to_a_supplement(lesson, kb):
    add(kb)
    drafts = [AnswerDraft(answer="", answerable=False), AnswerDraft(answer="Tak.")]
    async with lesson(researcher=[supplement(kb, "Nowe")], AnswerDraft=lambda user: drafts.pop(0)) as s:
        s.open_questions()
        s.ask("Czym są residua?")
        (answer,) = await s.replies(1)
        assert answer.content["answer"] == "Tak." and len(answer.content["sources"]) == 2


async def test_model_is_not_asked_again_with_the_same_fragments(lesson, kb):
    add(kb)
    draft = AnswerDraft(answer="", answerable=False)
    async with lesson(researcher=[supplement(kb)], AnswerDraft=lambda user: draft) as s:
        s.open_questions()
        s.ask("Czym są residua?")
        (reply,) = await s.replies(1)
        assert reply.gaia_protocol is G.KOMUNIKAT_LUKI and s.llm.count("AnswerDraft") == 1


async def test_answer_from_a_fragment_withdrawn_in_the_meantime_is_not_sent(lesson, kb):
    bad = add(kb)

    def write(user):
        KnowledgeBaseWriter(kb).withdraw(bad.id)
        return AnswerDraft(answer="Z błędnym.")

    async with lesson(researcher=[supplement(kb)], AnswerDraft=write) as s:
        s.open_questions()
        s.ask("Czym są residua?")
        (reply,) = await s.replies(1)
        assert reply.gaia_protocol is G.KOMUNIKAT_LUKI


async def test_model_failure_costs_one_question_and_not_the_mode(lesson, kb):
    add(kb)
    failures = [1, 1, 1]

    def write(user):
        if failures:
            failures.pop()
            raise RuntimeError
        return AnswerDraft(answer="Tak.")

    async with lesson(AnswerDraft=write) as s:
        s.open_questions()
        s.ask("Czym są residua?")
        s.ask("Czym są residua?")
        first, second = await s.replies(2)
        assert (first.gaia_protocol, first.performative) == (G.ODPOWIEDZ, P.FAILURE)
        assert second.performative is P.INFORM
        assert [m.performative for m in s.supervisor] == [P.AGREE]


async def test_question_waits_for_the_order_that_opens_the_mode(lesson, kb):
    add(kb)
    async with lesson() as s:
        s.ask("Czym są residua?")
        s.ask(" ")
        (refusal,) = await s.replies(1)  # handled after the question, which is still waiting
        assert refusal.performative is P.REFUSE and s.llm.calls == []
        s.open_questions()
        assert (await s.replies(2))[1].gaia_protocol is G.ODPOWIEDZ


async def test_modes_exclude_each_other(lesson, kb):
    add(kb)
    async with lesson([None]) as s:
        s.ask("Za wcześnie?")
        s.teach(Gap(topic="residua"))
        s.ask("Czym są residua?")
        s.open_questions()
        assert [m.performative for m in await s.replies(2)] == [P.REFUSE] * 2
        await wait_until(lambda: s.supervisor)
        assert [m.performative for m in s.supervisor] == [P.REFUSE]
    async with lesson() as s:
        s.open_questions()
        s.teach(Gap(topic="residua"))
        s.ask("Czym są residua?")
        await s.replies(1)
        assert s.told(G.KROK_NAUKI) == []


# -- closing and waiting -----------------------------------------------------


async def test_neither_a_person_nor_a_supplement_has_a_time_limit(lesson, kb, monkeypatch):
    limits = record_time_limits(monkeypatch)
    async with lesson(["dobrze"], [supplement(kb, "Nowe")]) as s:
        s.teach(Gap(topic="residua"))
        await s.scope()
    assert limits == {G.KONTROLA_ZROZUMIENIA: None, G.ZADANIE_UZUPELNIENIA: None}


@pytest.mark.parametrize("waiting_for", ["control answer", "supplement", "answer supplement"])
async def test_closing_the_session_interrupts_the_work(lesson, kb, waiting_for):
    if waiting_for == "control answer":
        add(kb)
    async with lesson([None]) as s:
        if waiting_for == "answer supplement":
            s.open_questions()
            s.ask("Czym są residua?")
        else:
            s.teach(Gap(topic="residua"))
        partner = s.partners["student" if waiting_for == "control answer" else "researcher"]
        await wait_until(lambda: any(m.performative is not P.INFORM for m in partner.received))
        query = partner.received[-1]
        s.send(G.ZAMKNIECIE_SESJI, P.INFORM)
        s.system.router.send(query.reply(P.INFORM, {"answer": "dobrze"}))
        s.ask("Czym są residua?")
        assert (await s.replies(1))[-1].performative is P.REFUSE
        assert all(m.performative is P.AGREE for m in s.supervisor)
        assert partner.received.count(query) == 1


async def test_question_still_waiting_for_the_mode_is_refused_at_the_end(lesson):
    async with lesson() as s:
        question = s.ask("Czym są residua?")
        s.send(G.ZAMKNIECIE_SESJI, P.INFORM)
        (reply,) = await s.replies(1)
        assert (reply.performative, reply.in_reply_to) == (P.REFUSE, question.reply_with)


async def test_gap_list_after_the_end_is_ignored(lesson, kb):
    add(kb)
    async with lesson() as s:
        s.send(G.ZAMKNIECIE_SESJI, P.INFORM)
        s.teach(Gap(topic="residua"))
        s.ask("Czym są residua?")
        assert (await s.replies(1))[0].performative is P.REFUSE
        assert s.supervisor == [] and s.told(G.KROK_NAUKI) == []


async def test_slow_model_does_not_block_other_actors(lesson, kb):
    add(kb)
    tool = SlowTool()

    def slow(answer):
        return lambda user: (tool.wait(), answer)[1]

    handlers = {
        "StepDraft": slow(StepDraft(content="a", control_question="?")),
        "DecisionDraft": slow(DecisionDraft(correct=True, decision="opanowana", feedback="")),
        "AnswerDraft": slow(AnswerDraft(answer="Tak.")),
    }
    async with lesson(["a"], **handlers) as s:
        s.teach(Gap(topic="residua"))
        await wait_until(tool.started.is_set)
        tool.release.set()
        await s.scope()
    async with lesson(**handlers) as s:
        tool.release.clear()
        tool.started.clear()
        s.open_questions()
        s.ask("Czym są residua?")
        await wait_until(tool.started.is_set)
        tool.release.set()
        await s.replies(1)
    assert tool.released == [True, True, True]
