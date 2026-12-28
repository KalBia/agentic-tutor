"""Researcher as an actor: the BADACZ role over messages (Report B, 10.1.4 and 11.1).

ZlecenieUzupełnieniaBazy and ŻądanieUzupełnienia are answered with ``agree`` and, after
the supplement cycle, with WynikUzupełnienia. The rules of the cycle live in
:class:`~agentic_tutor.agents.researcher.SupplementCycle`, the handling of orders in
:class:`~agentic_tutor.agents.session_actor.SessionActor`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable

from agentic_tutor.acl import ACLMessage, new_conversation_id
from agentic_tutor.agents.researcher import (
    SEARCH_LIMIT,
    WIDER_SEARCH_LIMIT,
    ResearcherAgent,
    SupplementCycle,
)
from agentic_tutor.agents.reviewer import verdict_from_reply
from agentic_tutor.agents.session_actor import MODEL_RETRY_PAUSES, SessionActor, call_model
from agentic_tutor.llm import error_name
from agentic_tutor.ontology import (
    LearningGoal,
    Material,
    SupplementRequest,
    SupplementResult,
    Verdict,
)
from agentic_tutor.orchestrator import (
    ActorStoppedError,
    AskTimeoutError,
    AskUndeliverableError,
    MessageRouter,
)

DEFAULT_VERDICT_TIMEOUT = 600.0
"""Seconds to wait for a Werdykt. One model call may take LLM_TIMEOUT (120 s) with a retry
and a fallback, and the Reviewer is shared by all sessions of the subject."""


class ResearcherActor(SessionActor):
    def __init__(
        self,
        name: str,
        router: MessageRouter,
        agent: ResearcherAgent,
        *,
        student: str,
        reviewer: str,
        goal: LearningGoal,
        verdict_timeout: float = DEFAULT_VERDICT_TIMEOUT,
        pauses: tuple[float, ...] = MODEL_RETRY_PAUSES,
    ) -> None:
        super().__init__(name, router)
        self.agent = agent
        self.student = student
        self.reviewer = reviewer
        self.goal = goal
        self.verdict_timeout = verdict_timeout
        self.pauses = pauses

    # -- messages ----------------------------------------------------------

    async def on_zlecenie_uzupelnienia_bazy(self, order: ACLMessage) -> None:
        subject = order.content.get("subject")
        if not subject:
            self._refuse(order, "zlecenie nie wskazuje przedmiotu")
            return
        self._start(order, lambda: self._reporting(order, self._initial_supplement(order, subject)))

    async def on_zadanie_uzupelnienia(self, msg: ACLMessage) -> None:
        try:
            request = SupplementRequest.model_validate(msg.content)
        except ValueError:
            self._refuse(msg, "nieczytelna treść żądania")
            return
        request.initial = False  # whatever the content says, only the Nadzorca orders the initial supplement
        self._start(msg, lambda: self._reporting(msg, self._point_supplement(request)))

    # -- orders and requests -----------------------------------------------

    async def _reporting(self, order: ACLMessage, work: Awaitable[SupplementResult]) -> ACLMessage:
        return self.agent.result_message(order, await work)

    def _failed(self, order: ACLMessage, error: Exception) -> ACLMessage:
        return self.agent.result_message(order, SupplementResult(success=False, error=error_name(error)))

    async def _initial_supplement(self, order: ACLMessage, subject: str) -> SupplementResult:
        query = self.agent.materials_query(
            self.student, new_conversation_id(self.agent.session_id, "materialy")
        )
        answer = await self._result_of(query)  # a person: no time limit
        goal = str(answer.content.get("goal") or "").strip() or subject
        materials = [Material.model_validate(m) for m in answer.content.get("materials") or []]
        self.goal.description = goal
        self.agent.kb.remember_goal(subject, goal)
        return await self._cycle(
            SupplementRequest(subject=subject, goal=goal, topic=goal, initial=True, course_materials=materials)
        )

    async def _point_supplement(self, request: SupplementRequest) -> SupplementResult:
        request.goal = request.goal or self.goal.text  # known only after the initial order
        return await self._cycle(request)

    # -- CYKL --------------------------------------------------------------

    async def _cycle(self, request: SupplementRequest) -> SupplementResult:
        """:meth:`ResearcherAgent.run_cycle` with the Werdykt arriving as a message."""
        conversation_id = new_conversation_id(self.agent.session_id, "weryf")
        candidates, search_error = await self._find_candidates(request)
        cycle = SupplementCycle(
            request, candidates, max_attempts=self.agent.max_attempts, search_error=search_error
        )
        while (material := cycle.next_material()) is not None:
            if cycle.failures_in_a_row and self.pauses:
                # The Reviewer does not retry (others wait for it), and three quick failures
                # would end the cycle within a short overload of the model.
                await asyncio.sleep(self.pauses[min(cycle.failures_in_a_row, len(self.pauses)) - 1])
            try:
                verdict = await self._verify(material, request, conversation_id)
                if cycle.on_verdict(material, verdict):
                    revised = await call_model(
                        self.agent.revise, material, verdict.justification, pauses=self.pauses
                    )
                    cycle.on_revised(revised)
            except ActorStoppedError:
                raise
            except (AskTimeoutError, AskUndeliverableError) as error:
                cycle.on_failure(material, error)
                break  # the Reviewer is not there: the next material would only wait as long
            except Exception as error:  # noqa: BLE001 - this material could not be processed, try the next one
                cycle.on_failure(material, error)
        return self.agent.result(cycle)

    async def _find_candidates(self, request: SupplementRequest) -> tuple[list[Material], str | None]:
        """:meth:`ResearcherAgent.find_candidates` with the search in a thread. The knowledge base
        is read here, on the event loop: sessions share its connection and reads take no lock."""
        found, error = await asyncio.to_thread(self.agent.search_materials, request, SEARCH_LIMIT)
        candidates = self.agent.select_candidates(request, found)
        if self.agent.needs_wider_search(found, candidates):
            wider, error = await asyncio.to_thread(self.agent.search_materials, request, WIDER_SEARCH_LIMIT)
            candidates = self.agent.select_candidates(request, wider + found)
        return candidates, error

    async def _verify(self, material: Material, request: SupplementRequest, conversation_id: str) -> Verdict:
        message = self.agent.material_message(material, request, conversation_id, self.reviewer)
        return verdict_from_reply(await self._result_of(message, timeout=self.verdict_timeout))
