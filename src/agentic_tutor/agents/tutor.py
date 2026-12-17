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
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from agentic_tutor.acl import AgentType, agent_name
from agentic_tutor.agents.common import format_fragments
from agentic_tutor.llm import LLM
from agentic_tutor.ontology import Fragment, FragmentStatus, Gap, LearningStep, StepDecision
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
