"""Tutor agent — roles NAUCZYCIEL (TUT mode) and MENTOR (MUT mode).

Aggregated into one agent type (§8.1): same BWB read permissions, same safety
constraints, the modes are mutually exclusive within a session.

NAUCZYCIEL:
  NAUCZYCIEL   = PrzekazanieListyLuk . KROK* . ZgłoszenieOpanowaniaZakresu
  KROK         = PrzygotowanieKroku . (NAUCZANIE | UZUPEŁNIENIE | LUKA)
  NAUCZANIE    = KrokNauki . KontrolaZrozumienia . DecyzjaOKolejnymKroku
  UZUPEŁNIENIE = ŻądanieUzupełnienia . WynikUzupełnienia . [LUKA]
  LUKA         = KomunikatLuki . AktualizacjaListyLuk

MENTOR:
  MENTOR    = ZlecenieTrybuPytań . (Pytanie . PrzygotowanieOdpowiedzi . ODPOWIEDŹ)* . ZamknięcieSesji
  ODPOWIEDŹ = Odpowiedź | ŻądanieUzupełnienia . WynikUzupełnienia . (PrzygotowanieOdpowiedzi . Odpowiedź | KomunikatLuki)

Grounding (safety of both roles): sources ⊆ {f ∈ BWB : f.status = accepted}
and sources ≠ ∅. The LLM only sees accepted fragments and the *code* sets
the sources, so a model cannot cite something outside BWB.

:class:`TutorAgent` holds the activities and the messages, :class:`TeachingPlan` the rules
of KROK*. The activities that ask the model do not touch the knowledge base, so that they
may run in a thread.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import partial
from typing import Literal

from pydantic import BaseModel, Field

from agentic_tutor.acl import (
    ACLMessage,
    AgentType,
    GaiaProtocol,
    InteractionProtocol,
    Performative,
    agent_name,
    new_conversation_id,
)
from agentic_tutor.agents.common import format_fragments
from agentic_tutor.llm import LLM
from agentic_tutor.ontology import (
    Fragment,
    FragmentStatus,
    Gap,
    GapState,
    LearningStep,
    StepDecision,
    TaughtStep,
)
from agentic_tutor.storage.knowledge_base import KnowledgeBase
from agentic_tutor.tools.calculations import SYNTAX, Equality, find_refuted, in_ordinary_arithmetic

logger = logging.getLogger(__name__)

STEP_SYSTEM = """\
You are the TEACHER of a tutoring system for technical students. Write ONE short learning
step (in Polish) on the given gap, then one control question about exactly this step.
Definitions, rules and methods come ONLY from the provided knowledge-base fragments — no
outside knowledge.

First decide "calculation": true when there is anything to calculate, determine, solve, prove
or transform here (a number, a matrix, an integral, a formula), also when the fragments give
only the general method; false only for a notion with nothing to work out.
- true: "content" gives the method in a few sentences and "example" ONE worked example: first
  what is calculated, then every intermediate result as a separate line. Take the example from
  the fragments; when they have none, apply their method to simple data of your own.
  "control_question" is a TASK of the same kind with different data: it gives all the data and
  asks for the result, like "Wyznacz wartości własne macierzy [[4, 1], [2, 3]]". Never ask what
  the method, the formula or the equation is.
- false: "content" explains the notion, "example" is empty unless the fragments have one, and
  "control_question" gives a small situation and asks what happens in it and why; the answer
  must not be a sentence of the step.
Then "solution": work out the control question line by line, as carefully as in an exam, and
only then "expected_answer": its result. The student sees neither.
Everything the student reads ("content", "example", "control_question") is written as in a
textbook: every formula in LaTeX between dollar signs, like $2\\pi i$, $|z - 2i| = 1$ or
$\\lim_{z \\to 2i} (z - 2i) f(z) = \\frac{1}{4i}$, simple fractions and numbers as plain text.
Never use the notation of a program there: no "**", no "*" for multiplication, no "pi" or "I"
in words, no "limit(...)" or "residue(...)". The task must not repeat the data of the example.
Then "equalities", the only field in the syntax of a computer algebra system: first the task,
then the example, "left" what is calculated and "right" your result, only when such a system
can check them. Check roots and eigenvalues by
putting each of them into the equation: left "2**2 - 5*2 + 6", right "0". Check an integral over
a closed curve with residues, never with integrate: left "2*pi*I*residue(1/(z**2 + 4), z, 2*I)",
right "pi/2". Syntax: """ + SYNTAX + """
Example: left "1/4 + 2/3", right "11/12".

The earlier steps of the session are listed when there are any. Do not repeat their
explanations, examples or questions. Build on what the student already did well and work on
what went wrong. Use no verb forms that show the gender of the student."""

DECISION_SYSTEM = """\
You are the TEACHER of a tutoring system. Judge the student's answer to the control
question. The expected answer is for you, the student has not seen it. It may be wrong.
First fill in "solution": work out the question yourself, line by line, from its data. When
your result differs from the expected one, check both and trust the one that is right.
Then "correct". A task is answered correctly only when the final result is right, in any
equivalent form (5/6 and 10/12) and order; the student does not have to show the calculation.
Other questions: the meaning counts, not the wording.
Then decide:
- "opanowana": correct and shows understanding; the correct result of a task is enough;
- "pogłębienie": basically right but shallow or incomplete — go deeper;
- "powtórzenie": wrong or missing — repeat the step differently.
Give brief feedback in Polish. After a wrong answer say where the mistake is and show the
correct solution. Do not ask anything in the feedback, the student cannot reply to it.
Write formulas in the feedback in LaTeX between dollar signs, like $z^2 + 4$ or $2\\pi i$, also
when the step or the question uses the notation of a program ("z**2", "2*I").
Use no verb forms that show the gender of the student: "Wynik jest poprawny", not
"Obliczyłeś" or "Obliczyłaś"."""

ANSWER_SYSTEM = """\
You are the MENTOR of a tutoring system. Answer the student's question in Polish
using ONLY the provided knowledge-base fragments. If they do not contain the
answer, say so instead of guessing."""


class StepDraft(BaseModel):
    # In the order in which the model should think.
    calculation: bool = Field(default=False, description="There is something to calculate, determine or solve")
    content: str
    example: list[str] = Field(default_factory=list, description="Lines of the worked example")
    control_question: str
    solution: str = Field(default="", description="The control question worked out")
    expected_answer: str = Field(default="", description="Correct answer to the control question")
    equalities: list[Equality] = Field(default_factory=list, description="Calculations to check")


class DecisionDraft(BaseModel):
    solution: str = Field(default="", description="The question worked out independently")
    correct: bool = Field(description="The student's answer is right")
    decision: Literal["powtórzenie", "pogłębienie", "opanowana"]
    feedback: str


class AnswerDraft(BaseModel):
    answer: str
    answerable: bool = True


NO_COVERAGE_REASON = "Brak zweryfikowanych materiałów w bazie wiedzy."
STEP_LIMIT_REASON = "Nie udało się potwierdzić opanowania w limicie kroków."
NO_ANSWER_REASON = "Baza wiedzy nie pokrywa tego pytania."
MAX_FRAGMENTS = 4  # for one step or answer
MAX_EARLIER_STEPS = 6  # shown to the model
_find_refuted = partial(find_refuted, timeout=5.0)  # seconds; the student is waiting


class TeachingPlan:
    """The gap list and the rules of KROK*, without any I/O.

    Gaps are never removed, only their state changes, and an open gap leaves that state only
    by a confirmed mastery, a failed supplement or the step limit. The report has no such
    limit; without it "powtórzenie" and "pogłębienie" could go on forever (docs/design.md,
    decision 1).
    """

    def __init__(self, gaps: list[Gap], *, max_steps: int) -> None:
        self.gaps = gaps
        self.max_steps = max_steps

    def next_gap(self) -> Gap | None:
        """„Są otwarte luki?”; None means ZgłoszenieOpanowaniaZakresu."""
        return next((gap for gap in self.gaps if gap.state is GapState.OPEN), None)

    def to_announce(self) -> list[Gap]:
        """Uncovered gaps the student was not told about; each is returned once."""
        gaps = [gap for gap in self.gaps if gap.state is GapState.UNCOVERED and not gap.announced]
        for gap in gaps:
            gap.announced = True
        return gaps

    def reason(self, gap: Gap) -> str:
        return STEP_LIMIT_REASON if gap.steps_taken >= self.max_steps else NO_COVERAGE_REASON

    def give_up(self, gap: Gap) -> None:
        gap.state = GapState.UNCOVERED

    def on_decision(self, gap: Gap, step: LearningStep, answer: str, decision: StepDecision) -> None:
        """AktualizacjaListyLuk."""
        gap.steps_taken += 1
        gap.taught.append(
            TaughtStep(content=step.content, question=step.control_question, answer=answer, decision=decision)
        )
        if decision is StepDecision.MASTERED:
            gap.state, gap.fragment_ids = GapState.MASTERED, step.sources
            return
        if decision is StepDecision.DEEPEN:
            gap.depth += 1
        if gap.steps_taken >= self.max_steps:
            self.give_up(gap)

    def states(self) -> dict[str, str]:
        return {gap.topic: gap.state.value for gap in self.gaps}


def _with_example(content: str, example: list[str]) -> str:
    """A Markdown list; inside one text the model often loses the line breaks."""
    lines = [line.strip().replace("$$", "$") for line in example if line.strip()]  # a block would break the list
    if all(line.startswith("- ") for line in lines):  # a single one is a minus
        lines = [line[2:] for line in lines]
    return "\n".join([content.strip(), "", *(f"- {line}" for line in lines)]).strip()


def _earlier_steps(gaps: list[Gap]) -> str:
    steps = [(gap.topic, step) for gap in gaps for step in gap.taught]
    return "\n---\n".join(
        f"Topic: {topic}\nStep: {step.content}\nQuestion: {step.question}\n"
        f"Student: {step.answer or '(no answer)'}\nOutcome: {step.decision.value}"
        for topic, step in steps[-MAX_EARLIER_STEPS:]
    )


class TutorAgent:
    agent_type = AgentType.TUTOR

    def __init__(
        self,
        session_id: str,
        llm: LLM,
        kb: KnowledgeBase,
        *,
        coverage_min_score: float,
        find_refuted: Callable[[list[Equality]], list[Equality]] = _find_refuted,
    ):
        self.session_id = session_id
        self.name = agent_name(AgentType.TUTOR, session_id)
        self.llm = llm
        self.kb = kb
        self.coverage_min_score = coverage_min_score
        self.find_refuted = find_refuted

    def coverage(self, subject: str, query: str) -> list[Fragment]:
        """Only accepted fragments — a withdrawn fragment no longer covers a gap."""
        return [
            f
            for f in self.kb.coverage(subject, query, min_score=self.coverage_min_score)
            if f.status is FragmentStatus.ACCEPTED
        ]

    def known_fragments(self, fragment_ids: list[str]) -> list[Fragment]:
        """Fragments recorded on a gap, if they are still accepted."""
        frags = (self.kb.get(fid) for fid in fragment_ids)
        return [f for f in frags if f is not None and f.status is FragmentStatus.ACCEPTED]

    def all_accepted(self, fragment_ids: list[str]) -> bool:
        return len(self.known_fragments(fragment_ids)) == len(fragment_ids)

    def fragments_for(self, subject: str, query: str, known_ids: list[str]) -> list[Fragment]:
        """What a step or an answer is built from: the fragments obtained for it, unless
        withdrawn since, and then the ones a search finds."""
        fragments = {f.id: f for f in [*self.known_fragments(known_ids), *self.coverage(subject, query)]}
        return list(fragments.values())[:MAX_FRAGMENTS]

    def fragments_for_gap(self, subject: str, gap: Gap) -> list[Fragment]:
        return self.fragments_for(subject, f"{gap.topic} {gap.description}", gap.fragment_ids)

    # --- NAUCZYCIEL -------------------------------------------------------

    def prepare_step(self, gap: Gap, fragments: list[Fragment], gaps: list[Gap]) -> LearningStep:
        """PrzygotowanieKroku. ``gaps``: the whole list, for the steps taken so far."""
        if not fragments:
            raise ValueError("Grounding: a learning step needs at least one accepted fragment")
        mode = {0: "introduce the topic", 1: "go deeper"}.get(gap.depth, "go deeper still")
        if gap.steps_taken and gap.depth == 0:
            mode = "explain again, differently and more simply"
        if gap.taught:
            mode += "; the example and the question need other data than in all the earlier steps"
        # Later the interview is out of date, and the model would go back to its data in every step.
        evidence = "" if gap.taught else gap.evidence
        prompt = (
            f"Gap: {gap.topic}\n{gap.description}\n"
            f"What the interview showed: {evidence or '(nothing)'}\nInstruction: {mode}\n\n"
            f"Earlier steps:\n{_earlier_steps(gaps) or '(none)'}\n\n"
            f"Knowledge-base fragments:\n{format_fragments(fragments)}"
        )
        draft = self.llm.ask_structured(STEP_SYSTEM, prompt, StepDraft)
        if wrong := self._wrong(draft):
            draft = self._rewritten(draft, prompt, wrong)
        return LearningStep(
            gap_id=gap.id,
            content=_with_example(draft.content, draft.example),
            control_question=draft.control_question,
            sources=[f.id for f in fragments],
            expected_answer=draft.expected_answer,
        )

    def _rewritten(self, draft: StepDraft, prompt: str, wrong: str) -> StepDraft:
        """The step written once more, or without its calculations when they stay doubtful."""
        prompt += f"\n\nYour last version had a wrong calculation: {wrong}. Write the step again."
        try:
            draft = self.llm.ask_structured(STEP_SYSTEM, prompt, StepDraft)
            if not self._wrong(draft):
                return draft
        except Exception as error:  # noqa: BLE001 - the first version is still good enough without its calculations
            logger.warning("%s: a step could not be corrected: %s", self.name, type(error).__name__)
        return draft.model_copy(update={"example": [], "expected_answer": ""})

    def _wrong(self, draft: StepDraft) -> str:
        text = "\n".join([draft.content, *draft.example, draft.control_question, draft.solution])
        equalities = in_ordinary_arithmetic(draft.equalities, text)
        wrong = "; ".join(str(equality) for equality in self.find_refuted(equalities))
        if wrong:
            logger.warning("%s: wrong calculation in a step: %s", self.name, wrong)
        return wrong

    def decide(self, step: LearningStep, answer: str) -> tuple[StepDecision, str]:  # DecyzjaOKolejnymKroku
        if not answer.strip():
            return StepDecision.REPEAT, "Brak odpowiedzi — powtórzmy ten krok."
        d = self.llm.ask_structured(
            DECISION_SYSTEM,
            f"Learning step:\n{step.content}\n\nControl question:\n{step.control_question}\n\n"
            f"Expected answer:\n{step.expected_answer or '(unknown, work it out first)'}\n\n"
            f"Student answer:\n{answer}",
            DecisionDraft,
        )
        decision = StepDecision(d.decision)
        if decision is StepDecision.MASTERED and not d.correct:
            decision = StepDecision.REPEAT
        return decision, d.feedback

    # --- MENTOR -----------------------------------------------------------

    def answer(self, question: str, fragments: list[Fragment]) -> tuple[str, list[str]] | None:
        """PrzygotowanieOdpowiedzi: returns (answer, sources) or None if BWB does not cover it."""
        if not fragments:
            return None
        draft = self.llm.ask_structured(
            ANSWER_SYSTEM,
            f"Question:\n{question}\n\nKnowledge-base fragments:\n{format_fragments(fragments)}",
            AnswerDraft,
        )
        if not draft.answerable:
            return None
        return draft.answer, [f.id for f in fragments]

    # --- messages ---------------------------------------------------------

    def _msg(self, receiver: str, gaia: GaiaProtocol, content: dict, **fields) -> ACLMessage:
        values = {"performative": Performative.INFORM, "protocol": InteractionProtocol.SINGLE, **fields}
        return ACLMessage(sender=self.name, receiver=receiver, gaia_protocol=gaia, content=content, **values)

    def _cite(self, fragment_ids: list[str]) -> list[str]:
        return [f.citation() for f in (self.kb.get(fid) for fid in fragment_ids) if f]

    def step_message(self, student: str, step: LearningStep) -> ACLMessage:
        """KrokNauki, with its sources from BWB."""
        return self._msg(
            student,
            GaiaProtocol.KROK_NAUKI,
            {"step": step.content, "sources": self._cite(step.sources)},
            conversation_id=new_conversation_id(self.session_id, "krok"),
        )

    def control_query(self, student: str, step: LearningStep, conversation_id: str) -> ACLMessage:
        """KontrolaZrozumienia, in the conversation of the step it is about."""
        return self._msg(
            student,
            GaiaProtocol.KONTROLA_ZROZUMIENIA,
            {"question": step.control_question},
            performative=Performative.QUERY_REF,
            protocol=InteractionProtocol.FIPA_QUERY,
            conversation_id=conversation_id,
        )

    def feedback_message(self, query: ACLMessage, decision: StepDecision, feedback: str) -> ACLMessage:
        """The outcome of the control question (docs/design.md, decision 2). It is an ``inform``
        and answers nothing, so it has no ``in_reply_to``."""
        return self._msg(
            query.receiver,
            GaiaProtocol.KONTROLA_ZROZUMIENIA,
            {"decision": decision.value, "feedback": feedback},
            protocol=InteractionProtocol.FIPA_QUERY,
            conversation_id=query.conversation_id,
        )

    def scope_message(
        self, supervisor: str, content: dict, performative: Performative = Performative.INFORM
    ) -> ACLMessage:
        """ZgłoszenieOpanowaniaZakresu; as ``failure``: teaching cannot go on (docs/design.md)."""
        return self._msg(
            supervisor,
            GaiaProtocol.ZGLOSZENIE_OPANOWANIA_ZAKRESU,
            content,
            performative=performative,
            conversation_id=new_conversation_id(self.session_id, "zakres"),
        )

    def gap_message(
        self, student: str, topic: str, reason: str, *, question: ACLMessage | None = None
    ) -> ACLMessage:
        """KomunikatLuki; the session goes on. In MUT it is the ``failure`` that ends the question."""
        content = {"topic": topic, "reason": reason}
        if question is not None:
            return question.reply(Performative.FAILURE, content, gaia_protocol=GaiaProtocol.KOMUNIKAT_LUKI)
        return self._msg(
            student,
            GaiaProtocol.KOMUNIKAT_LUKI,
            content,
            conversation_id=new_conversation_id(self.session_id, "luka"),
        )

    def answer_message(self, question: ACLMessage, text: str, sources: list[str]) -> ACLMessage:
        """Odpowiedź, with its sources from BWB."""
        content = {"answer": text, "sources": self._cite(sources)}
        return question.reply(Performative.INFORM, content, gaia_protocol=GaiaProtocol.ODPOWIEDZ)
