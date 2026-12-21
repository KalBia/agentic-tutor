"""Researcher agent — role BADACZ.

Liveness:
  BADACZ = [ZlecenieUzupełnieniaBazy . ProśbaOMateriały . PrzekazanieCeluiMateriałów . CYKL]
           . (ŻądanieUzupełnienia . CYKL)* . ZamknięcieSesji
  CYKL   = ProwadzenieLicznikaPrób . PoszukiwanieMateriałów
           . (PrzekazanieMateriałów . Werdykt . [ProwadzenieLicznikaPrób . [PoprawaMateriału]])*
           . WynikUzupełnienia

Safety (enforced in :class:`SupplementCycle`):
  * 0 ≤ licznikPrób ≤ 3; a new order/request resets it to 0
  * PrzekazanieMateriałów only while licznikPrób < 3
  * licznikPrób grows only after a verdict ≠ accepted for an *external* material
  * materials rejected in the verdict registry are never sent again
  * PoprawaMateriału(m) only if verdict(m) = needs revision
  * result = success ⇔ at least one material accepted in this cycle; an initial order also
    succeeds when BWB already covers the goal (docs/design.md, decision 9)
  * a point request (one gap / question) ends after the first acceptance

The cycle never writes to BWB — only the Reviewer does.
"""

from __future__ import annotations

import logging
import traceback
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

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
from agentic_tutor.agents.reviewer import ReviewerAgent, verdict_from_reply
from agentic_tutor.config import Settings
from agentic_tutor.llm import LLM
from agentic_tutor.ontology import (
    Material,
    SourceType,
    SupplementRequest,
    SupplementResult,
    Verdict,
    VerdictKind,
)
from agentic_tutor.storage.knowledge_base import KnowledgeBase
from agentic_tutor.tools.search import MaterialSearch

logger = logging.getLogger(__name__)

MAX_FAILURES_IN_A_ROW = 3
SEARCH_LIMIT = 8  # external candidates of one cycle
WIDER_SEARCH_LIMIT = 20  # the most a search provider returns for one request

REVISE_SYSTEM = """\
You are the RESEARCHER of a tutoring system. The reviewer asked you to fix a
study material. Rewrite it in Polish so that it addresses every remark of the
reviewer. Keep it concise, correct and focused on the topic. Do not invent
sources; return only the improved material text."""


def describe(error: BaseException) -> str:
    """Type and place of an error, for the log. Without the message: the one of an API
    error may quote the address or a part of the key."""
    frames = traceback.extract_tb(error.__traceback__)[-3:]
    places = [f"{Path(frame.filename).name}:{frame.lineno} {frame.name}" for frame in frames]
    return " < ".join([type(error).__name__, *reversed(places)])


class RevisedMaterial(BaseModel):
    content: str


class SupplementCycle:
    """State and rules of one CYKL, without any I/O.

    The driver (:meth:`ResearcherAgent.run_cycle` or an actor) verifies what
    :meth:`next_material` returns and reports back with :meth:`on_verdict` or
    :meth:`on_failure`.
    """

    def __init__(self, request: SupplementRequest, candidates: Iterable[Material], *, max_attempts: int = 3):
        self.request = request
        self.max_attempts = max_attempts
        self.attempts = 0  # licznikPrób
        self.accepted_fragment_ids: list[str] = []
        self.verdicts: list[Verdict] = []
        self.error: str | None = None
        self._candidates = deque(candidates)
        self._failures_in_a_row = 0

    def next_material(self) -> Material | None:
        """„Kontynuować?”: the next material for PrzekazanieMateriałów, None at the end of the cycle."""
        covered = self.request.is_point_request and bool(self.accepted_fragment_ids)
        if covered or self.attempts >= self.max_attempts or self._failures_in_a_row >= MAX_FAILURES_IN_A_ROW:
            return None
        return self._candidates.popleft() if self._candidates else None

    def on_verdict(self, material: Material, verdict: Verdict) -> bool:
        """Record a Werdykt; True when the material goes to PoprawaMateriału."""
        self._failures_in_a_row = 0
        self.verdicts.append(verdict)
        if verdict.kind is VerdictKind.ACCEPTED:
            self.accepted_fragment_ids += verdict.fragment_ids
            return False
        if material.source_type is not SourceType.EXTERNAL:
            # Rule 7 allows no "wymaga uzupełnienia" here. Revising anyway could loop
            # forever, because course materials do not raise licznikPrób.
            return False
        self.attempts += 1  # ProwadzenieLicznikaPrób
        return verdict.kind is VerdictKind.NEEDS_REVISION and self.attempts < self.max_attempts

    def on_revised(self, material: Material) -> None:
        self._candidates.appendleft(material)

    def on_failure(self, material: Material, error: BaseException) -> None:
        """The verification or the revision could not be done: drop the material.

        This is not an attempt (D3: an attempt ends with a verdict).
        """
        self._failures_in_a_row += 1
        self.error = type(error).__name__
        logger.warning("Material %s dropped, the cycle could not process it: %s", material.id, describe(error))

    def result(self) -> SupplementResult:
        return SupplementResult(
            success=bool(self.accepted_fragment_ids),
            new_fragment_ids=self.accepted_fragment_ids,
            attempts=self.attempts,
            verdicts=self.verdicts,
            error=self.error,
        )


@dataclass
class CycleOutcome:
    reply: ACLMessage  # WynikUzupełnienia (inform | failure) to the requester
    exchanged: list[ACLMessage] = field(default_factory=list)  # Researcher↔Reviewer traffic
    result: SupplementResult | None = None


class ResearcherAgent:
    agent_type = AgentType.RESEARCHER

    def __init__(
        self,
        session_id: str,
        llm: LLM,
        search: MaterialSearch,
        kb: KnowledgeBase,
        reviewer: ReviewerAgent | None = None,
        *,
        max_attempts: int = 3,
        coverage_min_score: float = Settings.coverage_min_score,
    ):
        self.session_id = session_id
        self.name = agent_name(AgentType.RESEARCHER, session_id)
        self.llm = llm
        self.search = search
        self.kb = kb
        self.reviewer = reviewer
        self.max_attempts = max_attempts
        self.coverage_min_score = coverage_min_score

    # ProśbaOMateriały (query-ref) — sent before the initial cycle.
    def materials_query(self, student: str, conversation_id: str) -> ACLMessage:
        return ACLMessage(
            performative=Performative.QUERY_REF,
            sender=self.name,
            receiver=student,
            protocol=InteractionProtocol.FIPA_QUERY,
            gaia_protocol=GaiaProtocol.PROSBA_O_MATERIALY,
            conversation_id=conversation_id,
            content={"ask": "Opisz cel nauki i przekaż zgromadzone materiały (slajdy, zadania, egzaminy)."},
        )

    # ŻądanieUzupełnienia (request) → WynikUzupełnienia
    def handle_request(self, msg: ACLMessage) -> CycleOutcome:
        return self.complete(msg, SupplementRequest.model_validate(msg.content))

    # ZlecenieUzupełnieniaBazy (request) → [ProśbaOMateriały ...] → WynikUzupełnienia.
    # The Supervisor's order carries no goal (R2): the goal and course materials
    # come from the student, so the caller builds the request.
    def complete(self, msg: ACLMessage, request: SupplementRequest) -> CycleOutcome:
        result, exchanged = self.run_cycle(request)
        return CycleOutcome(reply=self.result_message(msg, result), exchanged=exchanged, result=result)

    def result_message(self, order: ACLMessage, result: SupplementResult) -> ACLMessage:
        """WynikUzupełnienia, which closes the conversation of the order or request."""
        return order.reply(
            Performative.INFORM if result.success else Performative.FAILURE,
            result.model_dump(mode="json"),
            gaia_protocol=GaiaProtocol.WYNIK_UZUPELNIENIA,
        )

    def run_cycle(self, request: SupplementRequest) -> tuple[SupplementResult, list[ACLMessage]]:
        if self.reviewer is None:
            raise RuntimeError("run_cycle() calls the Reviewer object directly, but this Researcher has none")
        conversation_id = new_conversation_id(self.session_id, "weryf")
        exchanged: list[ACLMessage] = []
        cycle = SupplementCycle(request, self.find_candidates(request), max_attempts=self.max_attempts)

        while (material := cycle.next_material()) is not None:
            # PrzekazanieMateriałów (request) → Werdykt (inform)
            out = self.material_message(material, request, conversation_id, self.reviewer.name)
            exchanged.append(out)
            try:
                reply = self.reviewer.handle_material(out)
                verdict = verdict_from_reply(reply)
            except Exception as error:  # noqa: BLE001 - any model or storage error: the verification was not done
                exchanged.append(out.reply(Performative.FAILURE, gaia_protocol=GaiaProtocol.WERDYKT))
                cycle.on_failure(material, error)
                continue
            exchanged.append(reply)
            if cycle.on_verdict(material, verdict):
                try:
                    cycle.on_revised(self.revise(material, verdict.justification))
                except Exception as error:  # noqa: BLE001 - see above
                    cycle.on_failure(material, error)

        return self.result(cycle), exchanged

    def material_message(
        self, material: Material, request: SupplementRequest, conversation_id: str, reviewer: str
    ) -> ACLMessage:
        """PrzekazanieMateriałów (request) to the Reviewer ``reviewer`` (by name); the reply is the Werdykt."""
        return ACLMessage(
            performative=Performative.REQUEST,
            sender=self.name,
            receiver=reviewer,
            protocol=InteractionProtocol.FIPA_REQUEST,
            gaia_protocol=GaiaProtocol.PRZEKAZANIE_MATERIALOW,
            conversation_id=conversation_id,
            content={
                "material": material.model_dump(mode="json"),
                "goal": request.goal,
                "topic": request.topic,
            },
        )

    def after_verdict(self, verdict: Verdict, material: Material, attempts: int) -> tuple[Material | None, int]:
        """ProwadzenieLicznikaPrób and [PoprawaMateriału] after a Werdykt ≠ accepted.

        Returns the material to verify next — the same one, revised — or None when
        the cycle moves on to the next candidate, together with the new attempt count.
        """
        if material.source_type is SourceType.EXTERNAL:
            attempts += 1  # ProwadzenieLicznikaPrób
        if verdict.kind is VerdictKind.NEEDS_REVISION and attempts < self.max_attempts:
            return self.revise(material, verdict.justification), attempts  # PoprawaMateriału
        return None, attempts

    def find_candidates(self, request: SupplementRequest) -> list[Material]:
        """PoszukiwanieMateriałów: student materials first (initial order only), then search results."""
        found = self.search_materials(request, SEARCH_LIMIT)
        candidates = self.select_candidates(request, found)
        if self.needs_wider_search(found, candidates):
            found += self.search_materials(request, WIDER_SEARCH_LIMIT)
            candidates = self.select_candidates(request, found)
        return candidates

    def search_materials(self, request: SupplementRequest, limit: int) -> list[Material]:
        """The search call alone: it reads nothing from the knowledge base, so it may run in a thread."""
        query = " ".join(filter(None, [request.topic, request.question]))
        try:
            return list(self.search.search(request.subject, query, limit=limit))
        except Exception as error:  # noqa: BLE001 - the student's materials can still be verified
            logger.warning("Search failed, continuing without external materials: %s", describe(error))
            return []

    def select_candidates(self, request: SupplementRequest, found: list[Material]) -> list[Material]:
        """Drop duplicates, materials rejected earlier (verdict registry) and materials already in BWB."""
        skipped = self.kb.rejected_material_keys(request.subject)
        in_bwb: set[tuple[str, str]] = set()
        if request.course_materials:
            fragments = self.kb.fragments(request.subject, only_accepted=False)
            in_bwb = {(fragment.source, fragment.content) for fragment in fragments}
        course, external = [], []
        for material in [*request.course_materials, *found]:
            if material.id in skipped:
                continue
            skipped.add(material.id)
            if material.source_type is SourceType.COURSE:
                # The source is only a file name: two students may have a different "wyklad1.pdf".
                if (material.source, material.content) not in in_bwb:
                    course.append(material)
            elif not self.kb.has_source(request.subject, material.source):
                external.append(material)
        return course + external[:SEARCH_LIMIT]

    def needs_wider_search(self, found: list[Material], candidates: list[Material]) -> bool:
        """True when the known materials took the places of new ones. A search that returned
        less than it was asked for has nothing more to give."""
        external = sum(material.source_type is SourceType.EXTERNAL for material in candidates)
        return len(found) >= SEARCH_LIMIT and external < self.max_attempts

    def result(self, cycle: SupplementCycle) -> SupplementResult:
        """Wynik uzupełnienia of a finished cycle.

        An initial order also succeeds when BWB already covers the goal. Known materials are
        not verified again, so a new session of a well covered subject accepts nothing new.
        """
        result = cycle.result()
        request = cycle.request
        if not result.success and request.initial:
            covering = self.kb.coverage(request.subject, request.topic, min_score=self.coverage_min_score)
            result.already_covered = result.success = bool(covering)
        return result

    def revise(self, material: Material, remarks: str) -> Material:
        """PoprawaMateriału."""
        revised = self.llm.ask_structured(
            REVISE_SYSTEM,
            f"Reviewer remarks:\n{remarks}\n\nMaterial ({material.source}):\n{material.content}",
            RevisedMaterial,
        )
        return material.model_copy(update={"content": revised.content})
