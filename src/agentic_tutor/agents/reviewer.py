"""Reviewer agent — role RECENZENT.

One instance per subject, shared by all sessions (decision D4). Its mailbox
serialises requests (here: a lock), so BWB stays consistent and monotonic
without further synchronisation.

Liveness:  RECENZENT = (WERYFIKACJA | PRZEGLĄD)ω
  WERYFIKACJA = PrzekazanieMateriałów . WeryfikacjaMateriału . (ZapisDoBWB | ZapisUzasadnienia) . Werdykt
  PRZEGLĄD    = ZgłoszenieNiespójności . WeryfikacjaMateriału . (ZmianaStatusuFragmentu | ZapisUzasadnienia) . WynikPonownejWeryfikacji
"""

from __future__ import annotations

import threading
from typing import Literal

from pydantic import BaseModel, Field

from agentic_tutor.acl import ACLMessage, AgentType, GaiaProtocol, Performative, agent_name
from agentic_tutor.llm import LLM
from agentic_tutor.ontology import (
    Fragment,
    FragmentStatus,
    Material,
    SourceType,
    Verdict,
    VerdictKind,
)
from agentic_tutor.storage.knowledge_base import KnowledgeBase, KnowledgeBaseWriter

COURSE_REJECTION_REASONS = ("brak związku z celem nauki", "nieczytelny")

REVIEW_SYSTEM = """\
You are the REVIEWER of a tutoring system for technical university students.
You independently verify ONE candidate study material. Judge only two things:
is what it says factually / mathematically correct, and is it relevant to the topic.
A material does NOT have to be complete, cover the whole goal or solve any
particular exercise — it is one fragment of a larger knowledge base.
The existing knowledge-base fragments are a reference for checking consistency only.
Verdicts:
- "zaakceptowany": correct and relevant (the normal case for a good material);
- "wymaga uzupełnienia": relevant but contains a concrete error that can be fixed — name it;
- "odrzucony": off-topic, or wrong beyond repair.
Write a short justification (1-2 sentences) in Polish. Do not invent facts."""

COURSE_SYSTEM = """\
You are the REVIEWER of a tutoring system. The material comes from the student's
own course and is the reference for verification, so you only check two things:
is it related to the learning goal, and is it readable. Answer in Polish."""

INCONSISTENCY_SYSTEM = """\
You are the REVIEWER of a tutoring system. A student reported an inconsistency in
a knowledge-base fragment. Re-verify the fragment against the report and decide
whether it must be withdrawn. Justify in Polish. Do not invent facts."""


class ReviewAssessment(BaseModel):
    verdict: Literal["zaakceptowany", "wymaga uzupełnienia", "odrzucony"]
    justification: str
    topics: list[str] = Field(default_factory=list, description="Topics the material covers")
    difficulty: int = Field(default=3, ge=1, le=5)


class CourseAssessment(BaseModel):
    related_to_goal: bool
    readable: bool
    topics: list[str] = Field(default_factory=list)
    difficulty: int = Field(default=3, ge=1, le=5)


class InconsistencyAssessment(BaseModel):
    withdraw: bool
    justification: str


class ReviewerAgent:
    agent_type = AgentType.REVIEWER

    def __init__(self, subject: str, llm: LLM, kb: KnowledgeBase):
        self.subject = subject
        self.name = agent_name(AgentType.REVIEWER, subject.replace(" ", "_"))
        self.llm = llm
        self.kb = kb
        self._writer = KnowledgeBaseWriter(kb)  # the only writer of BWB
        self._mailbox = threading.Lock()

    # ------------------------------------------------------------------
    # WERYFIKACJA: PrzekazanieMateriałów (request) → Werdykt (inform)
    # ------------------------------------------------------------------

    def handle_material(self, msg: ACLMessage) -> ACLMessage:
        material = Material.model_validate(msg.content["material"])
        goal = msg.content["goal"]
        topic = msg.content.get("topic") or goal
        with self._mailbox:
            verdict = self._verify(material, goal, topic)
        # Every verdict, also "odrzucony", is an inform: the verification was done.
        return msg.reply(
            Performative.INFORM,
            {"verdict": verdict.model_dump(mode="json")},
            gaia_protocol=GaiaProtocol.WERDYKT,
        )

    def _verify(self, material: Material, goal: str, topic: str) -> Verdict:
        if material.source_type is SourceType.COURSE:
            verdict, topics, difficulty = self._verify_course(material, goal)
        else:
            verdict, topics, difficulty = self._verify_external(material, topic)

        if verdict.kind is VerdictKind.ACCEPTED:  # ZapisDoBWB
            fragment = self._writer.add_fragment(
                Fragment(
                    subject=self.subject,
                    content=material.content,
                    source=material.source,
                    source_type=material.source_type,
                    topics=topics or material.topics,
                    related=[s.fragment.id for s in self.kb.search(self.subject, material.content, limit=3)],
                    difficulty=difficulty,
                )
            )
            verdict.fragment_ids = [fragment.id]
        else:  # ZapisUzasadnienia
            self._writer.record_verdict(self.subject, material.id, verdict)
        return verdict

    def _verify_course(self, material: Material, goal: str) -> tuple[Verdict, list[str], int]:
        """Rule 7 / D6: course material is only accepted or rejected, and rejected only
        when unrelated to the goal or unreadable."""
        a = self.llm.ask_structured(
            COURSE_SYSTEM,
            f"Learning goal:\n{goal}\n\nCourse material ({material.source}):\n{material.content}",
            CourseAssessment,
        )
        if a.related_to_goal and a.readable:
            return Verdict(material_id=material.id, kind=VerdictKind.ACCEPTED), a.topics, a.difficulty
        reason = COURSE_REJECTION_REASONS[0] if not a.related_to_goal else COURSE_REJECTION_REASONS[1]
        return Verdict(material_id=material.id, kind=VerdictKind.REJECTED, justification=reason), [], 3

    def _verify_external(self, material: Material, topic: str) -> tuple[Verdict, list[str], int]:
        context = self.kb.search(self.subject, material.content, limit=3)
        context_text = "\n---\n".join(f"{s.fragment.citation()}\n{s.fragment.content}" for s in context)
        a = self.llm.ask_structured(
            REVIEW_SYSTEM,
            f"Topic:\n{topic}\n\n"
            f"Existing knowledge base fragments (reference for consistency only):\n{context_text or '(none)'}\n\n"
            f"Candidate material ({material.source}):\n{material.content}",
            ReviewAssessment,
        )
        kind = VerdictKind(a.verdict)
        justification = a.justification.strip()
        if kind is not VerdictKind.ACCEPTED and not justification:
            justification = "Brak uzasadnienia od modelu — materiał wymaga ręcznej oceny."
        return Verdict(material_id=material.id, kind=kind, justification=justification), a.topics, a.difficulty

    # ------------------------------------------------------------------
    # PRZEGLĄD: ZgłoszenieNiespójności (request) → WynikPonownejWeryfikacji (inform)
    # ------------------------------------------------------------------

    def handle_inconsistency(self, msg: ACLMessage) -> ACLMessage:
        fragment_id = msg.content["fragment_id"]
        description = msg.content["description"]
        with self._mailbox:
            fragment = self.kb.get(fragment_id)
            if fragment is None or fragment.status is FragmentStatus.WITHDRAWN:
                return msg.reply(
                    Performative.REFUSE,
                    {"fragment_id": fragment_id, "reason": "fragment nie istnieje albo został już wycofany"},
                )
            a = self.llm.ask_structured(
                INCONSISTENCY_SYSTEM,
                f"Fragment {fragment.citation()}:\n{fragment.content}\n\nStudent report:\n{description}",
                InconsistencyAssessment,
            )
            justification = a.justification.strip() or "Brak uzasadnienia od modelu."
            if a.withdraw:
                self._writer.withdraw(fragment_id)  # status change, never deletion
                outcome = "wycofany"
            else:
                outcome = "utrzymany"
            self._writer.record_verdict(
                self.subject,
                f"przeglad:{fragment_id}",
                Verdict(
                    material_id=fragment_id,
                    kind=VerdictKind.REJECTED if a.withdraw else VerdictKind.ACCEPTED,
                    justification=justification,
                ),
            )
        return msg.reply(
            Performative.INFORM,
            {"fragment_id": fragment_id, "outcome": outcome, "justification": justification},
            gaia_protocol=GaiaProtocol.WYNIK_PONOWNEJ_WERYFIKACJI,
        )


def verdict_from_reply(reply: ACLMessage) -> Verdict:
    return Verdict.model_validate(reply.content["verdict"])

