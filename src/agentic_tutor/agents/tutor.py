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

from typing import Literal

from pydantic import BaseModel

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
)
from agentic_tutor.storage.knowledge_base import KnowledgeBase

STEP_SYSTEM = """\
You are the TEACHER of a tutoring system for technical students. Write ONE short
learning step (in Polish) on the given gap, using ONLY the provided knowledge-base
fragments — no outside knowledge. Then write one control question that checks
understanding of exactly this step."""

DECISION_SYSTEM = """\
You are the TEACHER of a tutoring system. Judge the student's answer to the
control question. Decide:
- "opanowana": the answer shows understanding;
- "pogłębienie": basically right but shallow — go deeper;
- "powtórzenie": wrong or missing — repeat the step differently.
Give brief feedback in Polish."""

ANSWER_SYSTEM = """\
You are the MENTOR of a tutoring system. Answer the student's question in Polish
using ONLY the provided knowledge-base fragments. If they do not contain the
answer, say so instead of guessing."""


class StepDraft(BaseModel):
    content: str
    control_question: str


class DecisionDraft(BaseModel):
    decision: Literal["powtórzenie", "pogłębienie", "opanowana"]
    feedback: str


class AnswerDraft(BaseModel):
    answer: str
    answerable: bool = True


NO_COVERAGE_REASON = "Brak zweryfikowanych materiałów w bazie wiedzy."
STEP_LIMIT_REASON = "Nie udało się potwierdzić opanowania w limicie kroków."
NO_ANSWER_REASON = "Baza wiedzy nie pokrywa tego pytania."
MAX_FRAGMENTS = 4  # for one step or answer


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

    def on_decision(self, gap: Gap, step: LearningStep, decision: StepDecision) -> None:
        """AktualizacjaListyLuk."""
        gap.steps_taken += 1
        if decision is StepDecision.MASTERED:
            gap.state, gap.fragment_ids = GapState.MASTERED, step.sources
            return
        if decision is StepDecision.DEEPEN:
            gap.depth += 1
        if gap.steps_taken >= self.max_steps:
            self.give_up(gap)

    def states(self) -> dict[str, str]:
        return {gap.topic: gap.state.value for gap in self.gaps}


class TutorAgent:
    agent_type = AgentType.TUTOR

    def __init__(self, session_id: str, llm: LLM, kb: KnowledgeBase, *, coverage_min_score: float):
        self.session_id = session_id
        self.name = agent_name(AgentType.TUTOR, session_id)
        self.llm = llm
        self.kb = kb
        self.coverage_min_score = coverage_min_score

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

    def prepare_step(self, gap: Gap, fragments: list[Fragment]) -> LearningStep:  # PrzygotowanieKroku
        if not fragments:
            raise ValueError("Grounding: a learning step needs at least one accepted fragment")
        mode = {0: "introduce the topic", 1: "go deeper"}.get(gap.depth, "go deeper still")
        if gap.steps_taken and gap.depth == 0:
            mode = "explain again, differently and more simply"
        draft = self.llm.ask_structured(
            STEP_SYSTEM,
            f"Gap: {gap.topic}\n{gap.description}\nInstruction: {mode}\n\n"
            f"Knowledge-base fragments:\n{format_fragments(fragments)}",
            StepDraft,
        )
        return LearningStep(
            gap_id=gap.id,
            content=draft.content,
            control_question=draft.control_question,
            sources=[f.id for f in fragments],
        )

    def decide(self, step: LearningStep, answer: str) -> tuple[StepDecision, str]:  # DecyzjaOKolejnymKroku
        if not answer.strip():
            return StepDecision.REPEAT, "Brak odpowiedzi — powtórzmy ten krok."
        d = self.llm.ask_structured(
            DECISION_SYSTEM,
            f"Learning step:\n{step.content}\n\nControl question:\n{step.control_question}\n\n"
            f"Student answer:\n{answer}",
            DecisionDraft,
        )
        return StepDecision(d.decision), d.feedback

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
