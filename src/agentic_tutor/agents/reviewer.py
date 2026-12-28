"""Reviewer agent — role RECENZENT.

One instance per subject, shared by all sessions (decision D4). Its mailbox
serialises requests (``handle_*`` called directly: a lock), so BWB stays consistent
and monotonic without further synchronisation.

Each activity is split into a part that asks the model and may run in a thread
(``assess``, ``reassess``) and a part that uses the knowledge base and may not
(``reference``, ``record``, ``reported_fragment``, ``record_review``).

Liveness:  RECENZENT = (WERYFIKACJA | PRZEGLĄD)ω
  WERYFIKACJA = PrzekazanieMateriałów . WeryfikacjaMateriału . (ZapisDoBWB | ZapisUzasadnienia) . Werdykt
  PRZEGLĄD    = ZgłoszenieNiespójności . WeryfikacjaMateriału . (ZmianaStatusuFragmentu | ZapisUzasadnienia) . WynikPonownejWeryfikacji
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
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
from agentic_tutor.tools.calculations import SYNTAX, Equality, find_refuted, in_ordinary_arithmetic

COURSE_REJECTION_REASONS = ("brak związku z celem nauki", "nieczytelny")
TEACHES_NOTHING = "Materiał niczego nie wyjaśnia: brak definicji, metody i przykładu z rozwiązaniem."

REVIEW_SYSTEM = """\
You are the REVIEWER of a tutoring system for technical university students.
You independently verify ONE candidate study material. Judge only three things:
is what it says factually / mathematically correct, is it relevant to the topic, and
does it explain anything about the topic.
A material does NOT have to be complete, cover the whole goal or solve any
particular exercise — it is one fragment of a larger knowledge base.
The existing knowledge-base fragments are a reference for checking consistency only.
Verdicts:
- "zaakceptowany": correct, relevant and explaining something (the normal case for a good material);
- "wymaga uzupełnienia": relevant but contains a concrete error that can be fixed — name it;
- "odrzucony": off-topic, explaining nothing, or wrong beyond repair.
Write a short justification (1-2 sentences) in Polish. Do not invent facts.

First fill in "explains": can a student learn something about the topic from this text
alone? true for a definition, a theorem, a property, a method, a derivation or an example
with its solution, also when it is short, incomplete or surrounded by remains of a web page.
false for exercises without solutions, menus and lists of links, tables of contents,
syllabuses, advertisements, instructions of a calculator or a program, and texts that only
mention the topic.

Then fill in "equalities": up to 5 calculations of the material that a computer algebra
system can check. For each one "quote" the words of the material, then write down what the
quote claims as "left" and "right". You are a copyist here: when the quoted result is
wrong, the wrong result goes to "right". Do not correct it and do not calculate anything.
Only equalities claimed to be true for all values of their variables; no definitions, no
equations to solve, no approximations. Syntax: """ + SYNTAX + """
Example: quote "pochodna x^2 wynosi 3x", left "diff(x**2, x)", right "3*x".
Leave the list empty when there is nothing to check."""

COURSE_SYSTEM = """\
You are the REVIEWER of a tutoring system. The material comes from the student's
own course and is the reference for verification, so you only check two things:
is it related to the learning goal, and is it readable. Answer in Polish."""

INCONSISTENCY_SYSTEM = """\
You are the REVIEWER of a tutoring system. A student reported an inconsistency in
a knowledge-base fragment. Re-verify the fragment against the report and decide
whether it must be withdrawn. Justify in Polish. Do not invent facts."""


class QuotedEquality(Equality):
    """A calculation of the material. Without the quote the model tends to write down the
    correct result instead of the claimed one, and there is nothing left to refute."""

    quote: str = Field(description="The words of the material that claim the equality")


class ReviewAssessment(BaseModel):
    # Before the verdict on purpose: the model writes the fields in this order.
    explains: bool = Field(description="The text itself teaches something about the topic")
    equalities: list[QuotedEquality] = Field(default_factory=list, description="Calculations to check")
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


@dataclass
class MaterialReview:
    """The outcome of WeryfikacjaMateriału, not recorded yet."""

    verdict: Verdict
    topics: list[str] = field(default_factory=list)
    difficulty: int = 3
    registry_key: str | None = None  # when the verdict does not concern the material alone


def unrelated_key(material_id: str, goal: str) -> str:
    """Key of a course material rejected as unrelated to ``goal``: it may fit another goal."""
    return f"{material_id}@{hashlib.sha256(goal.encode('utf-8', 'surrogatepass')).hexdigest()[:16]}"


class ReviewerAgent:
    agent_type = AgentType.REVIEWER

    def __init__(
        self,
        subject: str,
        llm: LLM,
        kb: KnowledgeBase,
        *,
        find_refuted: Callable[[list[Equality]], list[Equality]] = find_refuted,
    ):
        self.subject = subject
        # Subjects that differ only by a space or an underscore share a file of the knowledge
        # base, but they must not share the Reviewer: it writes under its own subject.
        scope = subject.replace("%", "%25").replace("_", "%5F").replace(" ", "_")
        self.name = agent_name(AgentType.REVIEWER, scope)
        self.llm = llm
        self.kb = kb
        self.find_refuted = find_refuted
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
            if self.is_withdrawn(material):
                return self.withdrawn_message(msg)
            review = self.assess(material, goal, topic, self.reference(material))
            verdict = self.record(material, review)
        return self.verdict_message(msg, verdict)

    def verdict_message(self, msg: ACLMessage, verdict: Verdict) -> ACLMessage:
        """Werdykt. Every verdict, also "odrzucony", is an inform: the verification was done."""
        return msg.reply(
            Performative.INFORM,
            {"verdict": verdict.model_dump(mode="json")},
            gaia_protocol=GaiaProtocol.WERDYKT,
        )

    def reference(self, material: Material) -> list[Fragment]:
        """Accepted fragments the material is compared with."""
        return [s.fragment for s in self.kb.search(self.subject, material.content, limit=3)]

    def assess(self, material: Material, goal: str, topic: str, reference: list[Fragment]) -> MaterialReview:
        """WeryfikacjaMateriału."""
        if material.source_type is SourceType.COURSE:
            return self._assess_course(material, goal)
        return self._assess_external(material, topic, reference)

    def record(self, material: Material, review: MaterialReview) -> Verdict:
        """ZapisDoBWB or ZapisUzasadnienia."""
        verdict = review.verdict
        if verdict.kind is not VerdictKind.ACCEPTED:
            self._writer.record_verdict(self.subject, review.registry_key or material.id, verdict)
            return verdict
        # The Researcher skips known materials, but two sessions may send the same page
        # before either of them is verified.
        fragment = self._fragment_of(material, FragmentStatus.ACCEPTED)
        if fragment is None:
            fragment = self._writer.add_fragment(
                Fragment(
                    subject=self.subject,
                    content=material.content,
                    source=material.source,
                    source_type=material.source_type,
                    topics=review.topics or material.topics,
                    related=[f.id for f in self.reference(material)],
                    difficulty=review.difficulty,
                )
            )
        verdict.fragment_ids = [fragment.id]
        return verdict

    def is_withdrawn(self, material: Material) -> bool:
        """True for a material withdrawn after the Researcher had put it on its list. Accepting
        it again would undo the withdrawal, which the status may never do."""
        return self._fragment_of(material, FragmentStatus.WITHDRAWN) is not None

    def withdrawn_message(self, msg: ACLMessage) -> ACLMessage:
        return msg.reply(Performative.REFUSE, {"reason": "materiał został już wycofany z bazy wiedzy"})

    def _fragment_of(self, material: Material, status: FragmentStatus) -> Fragment | None:
        for fragment in self.kb.fragments(self.subject, only_accepted=False):
            if (fragment.source, fragment.content, fragment.status) == (material.source, material.content, status):
                return fragment
        return None

    def _assess_course(self, material: Material, goal: str) -> MaterialReview:
        """Rule 7 / D6: course material is only accepted or rejected, and rejected only
        when unrelated to the goal or unreadable."""
        a = self.llm.ask_structured(
            COURSE_SYSTEM,
            f"Learning goal:\n{goal}\n\nCourse material ({material.source}):\n{material.content}",
            CourseAssessment,
        )
        if a.related_to_goal and a.readable:
            accepted = Verdict(material_id=material.id, kind=VerdictKind.ACCEPTED)
            return MaterialReview(accepted, a.topics, a.difficulty)
        reason = COURSE_REJECTION_REASONS[0] if not a.related_to_goal else COURSE_REJECTION_REASONS[1]
        return MaterialReview(
            Verdict(material_id=material.id, kind=VerdictKind.REJECTED, justification=reason),
            registry_key=None if a.related_to_goal else unrelated_key(material.id, goal),
        )

    def _assess_external(self, material: Material, topic: str, reference: list[Fragment]) -> MaterialReview:
        context_text = "\n---\n".join(f"{f.citation()}\n{f.content}" for f in reference)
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
        if not a.explains and kind is not VerdictKind.REJECTED:
            # Not "wymaga uzupełnienia": the Researcher would have to make the content up.
            kind = VerdictKind.REJECTED
            justification = TEACHES_NOTHING
        equalities = in_ordinary_arithmetic(a.equalities, material.content)
        if kind is VerdictKind.ACCEPTED and (wrong := self.find_refuted(equalities)):
            # The tool can only take an acceptance back; it never accepts a material itself.
            kind = VerdictKind.NEEDS_REVISION
            justification = "Błędny rachunek: " + "; ".join(str(equality) for equality in wrong)
        verdict = Verdict(material_id=material.id, kind=kind, justification=justification)
        return MaterialReview(verdict, a.topics, a.difficulty)

    # ------------------------------------------------------------------
    # PRZEGLĄD: ZgłoszenieNiespójności (request) → WynikPonownejWeryfikacji (inform)
    # ------------------------------------------------------------------

    def handle_inconsistency(self, msg: ACLMessage) -> ACLMessage:
        with self._mailbox:
            fragment = self.reported_fragment(msg.content["fragment_id"])
            if fragment is None:
                return self.no_fragment_message(msg)
            assessment = self.reassess(fragment, msg.content["description"])
            return self.review_message(msg, fragment, self.record_review(fragment, assessment), assessment)

    def reported_fragment(self, fragment_id: str) -> Fragment | None:
        """The fragment to verify again; None when there is nothing to withdraw any more."""
        fragment = self.kb.get(fragment_id)
        if fragment is None or fragment.subject != self.subject or fragment.status is FragmentStatus.WITHDRAWN:
            return None
        return fragment

    def reassess(self, fragment: Fragment, description: str) -> InconsistencyAssessment:
        """WeryfikacjaMateriału of a fragment that is already in BWB."""
        assessment = self.llm.ask_structured(
            INCONSISTENCY_SYSTEM,
            f"Fragment {fragment.citation()}:\n{fragment.content}\n\nStudent report:\n{description}",
            InconsistencyAssessment,
        )
        assessment.justification = assessment.justification.strip() or "Brak uzasadnienia od modelu."
        return assessment

    def record_review(self, fragment: Fragment, assessment: InconsistencyAssessment) -> str:
        """ZmianaStatusuFragmentu (never deletion) and ZapisUzasadnienia; returns the outcome."""
        if assessment.withdraw:
            self._writer.withdraw(fragment.id)
        self._writer.record_verdict(
            self.subject,
            f"przeglad:{fragment.id}",
            Verdict(
                material_id=fragment.id,
                kind=VerdictKind.REJECTED if assessment.withdraw else VerdictKind.ACCEPTED,
                justification=assessment.justification,
            ),
        )
        return "wycofany" if assessment.withdraw else "utrzymany"

    def review_message(
        self, msg: ACLMessage, fragment: Fragment, outcome: str, assessment: InconsistencyAssessment
    ) -> ACLMessage:
        """WynikPonownejWeryfikacji."""
        return msg.reply(
            Performative.INFORM,
            {"fragment_id": fragment.id, "outcome": outcome, "justification": assessment.justification},
            gaia_protocol=GaiaProtocol.WYNIK_PONOWNEJ_WERYFIKACJI,
        )

    def no_fragment_message(self, msg: ACLMessage) -> ACLMessage:
        return msg.reply(
            Performative.REFUSE,
            {
                "fragment_id": msg.content["fragment_id"],
                "reason": "fragment nie istnieje albo został już wycofany",
            },
        )


def verdict_from_reply(reply: ACLMessage) -> Verdict:
    return Verdict.model_validate(reply.content["verdict"])

