"""Researcher agent — role BADACZ.

Liveness:
  BADACZ = [ZlecenieUzupełnieniaBazy . ProśbaOMateriały . PrzekazanieCeluiMateriałów . CYKL]
           . (ŻądanieUzupełnienia . CYKL)* . ZamknięcieSesji
  CYKL   = ProwadzenieLicznikaPrób . PoszukiwanieMateriałów
           . (PrzekazanieMateriałów . Werdykt . [ProwadzenieLicznikaPrób . [PoprawaMateriału]])*
           . WynikUzupełnienia

Safety (enforced in :meth:`ResearcherAgent.run_cycle`):
  * 0 ≤ licznikPrób ≤ 3; a new order/request resets it to 0
  * PrzekazanieMateriałów only while licznikPrób < 3
  * licznikPrób grows only after a verdict ≠ accepted for an *external* material
  * materials rejected in the verdict registry are never sent again
  * PoprawaMateriału(m) only if verdict(m) = needs revision
  * result = success ⇔ at least one material accepted in this cycle
  * a point request (one gap / question) ends after the first acceptance

The cycle never writes to BWB — only the Reviewer does.
"""

from __future__ import annotations

from dataclasses import dataclass, field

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

REVISE_SYSTEM = """\
You are the RESEARCHER of a tutoring system. The reviewer asked you to fix a
study material. Rewrite it in Polish so that it addresses every remark of the
reviewer. Keep it concise, correct and focused on the topic. Do not invent
sources; return only the improved material text."""


class RevisedMaterial(BaseModel):
    content: str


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
    ):
        self.session_id = session_id
        self.name = agent_name(AgentType.RESEARCHER, session_id)
        self.llm = llm
        self.search = search
        self.kb = kb
        self.reviewer = reviewer
        self.max_attempts = max_attempts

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
        performative = Performative.INFORM if result.success else Performative.FAILURE
        reply = msg.reply(
            performative,
            result.model_dump(mode="json"),
            gaia_protocol=GaiaProtocol.WYNIK_UZUPELNIENIA,
        )
        return CycleOutcome(reply=reply, exchanged=exchanged, result=result)

    def run_cycle(self, request: SupplementRequest) -> tuple[SupplementResult, list[ACLMessage]]:
        conversation_id = new_conversation_id(self.session_id, "weryf")
        exchanged: list[ACLMessage] = []

        attempts = 0  # ProwadzenieLicznikaPrób: reset for every order / request
        candidates = self.find_candidates(request)  # PoszukiwanieMateriałów
        accepted_fragment_ids: list[str] = []
        verdicts = []

        def done() -> bool:
            if attempts >= self.max_attempts:
                return True
            return request.is_point_request and bool(accepted_fragment_ids)

        while candidates and not done():
            material = candidates.pop(0)
            while True:
                if self.reviewer is None:
                    raise RuntimeError(
                        "run_cycle() calls the Reviewer object directly; a message-driven Researcher "
                        "sends material_message() and applies after_verdict() to the Werdykt instead"
                    )
                # PrzekazanieMateriałów (request) → Werdykt (inform)
                out = self.material_message(material, request, conversation_id, self.reviewer.name)
                reply = self.reviewer.handle_material(out)
                exchanged += [out, reply]
                verdict = verdict_from_reply(reply)
                verdicts.append(verdict)

                if verdict.kind is VerdictKind.ACCEPTED:
                    accepted_fragment_ids += verdict.fragment_ids
                    break
                material, attempts = self.after_verdict(verdict, material, attempts)
                if material is None:
                    break  # rejected (or out of attempts): go to the next candidate

        result = SupplementResult(
            success=bool(accepted_fragment_ids),
            new_fragment_ids=accepted_fragment_ids,
            attempts=attempts,
            verdicts=verdicts,
        )
        return result, exchanged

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
            return self._revise(material, verdict.justification), attempts  # PoprawaMateriału
        return None, attempts

    def find_candidates(self, request: SupplementRequest) -> list[Material]:
        """Student materials first (initial order only), then search results,
        skipping materials rejected earlier (verdict registry) and sources already in BWB."""
        rejected = self.kb.rejected_material_keys(request.subject)
        query = " ".join(filter(None, [request.topic, request.question]))
        found = self.search.search(request.subject, query, limit=8)
        candidates = list(request.course_materials) + found
        return [
            m
            for m in candidates
            if m.id not in rejected and not self.kb.has_source(request.subject, m.source)
        ]

    def _revise(self, material: Material, remarks: str) -> Material:
        revised = self.llm.ask_structured(
            REVISE_SYSTEM,
            f"Reviewer remarks:\n{remarks}\n\nMaterial ({material.source}):\n{material.content}",
            RevisedMaterial,
        )
        return material.model_copy(update={"content": revised.content})
