"""Researcher as an actor: the BADACZ role over messages (Report B, 10.1.4 and 11.1).

ZlecenieUzupełnieniaBazy and ŻądanieUzupełnienia are answered with ``agree`` and, after
the supplement cycle, with WynikUzupełnienia. The rules of the cycle live in
:class:`~agentic_tutor.agents.researcher.SupplementCycle`.

The work runs in a task of its own instead of the message handler: an actor runs one
handler at a time, so ZamknięcieSesji would otherwise wait until the cycle ends.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from agentic_tutor.acl import ACLMessage, Performative, new_conversation_id
from agentic_tutor.agents.researcher import (
    SEARCH_LIMIT,
    WIDER_SEARCH_LIMIT,
    ResearcherAgent,
    SupplementCycle,
    describe,
)
from agentic_tutor.agents.reviewer import verdict_from_reply
from agentic_tutor.ontology import Material, SupplementRequest, SupplementResult, Verdict
from agentic_tutor.orchestrator import (
    Actor,
    ActorStoppedError,
    AskTimeoutError,
    AskUndeliverableError,
    DeadLetterReason,
    MessageRouter,
)

DEFAULT_VERDICT_TIMEOUT = 600.0
"""Seconds to wait for a Werdykt. One model call may take LLM_TIMEOUT (120 s) with a retry
and a fallback, and the Reviewer is shared by all sessions of the subject."""

logger = logging.getLogger(__name__)


class NotDoneError(RuntimeError):
    """The other agent answered with ``refuse`` or ``failure``."""


class ResearcherActor(Actor):
    def __init__(
        self,
        name: str,
        router: MessageRouter,
        agent: ResearcherAgent,
        *,
        student: str,
        reviewer: str,
        verdict_timeout: float = DEFAULT_VERDICT_TIMEOUT,
    ) -> None:
        super().__init__(name, router)
        self.agent = agent
        self.student = student
        self.reviewer = reviewer
        self.verdict_timeout = verdict_timeout
        self.closing: ACLMessage | None = None
        self._work: set[asyncio.Task[None]] = set()
        self._one_cycle = asyncio.Lock()

    # -- messages ----------------------------------------------------------

    async def on_zlecenie_uzupelnienia_bazy(self, order: ACLMessage) -> None:
        subject = order.content.get("subject")
        if not subject:
            self._refuse(order, "zlecenie nie wskazuje przedmiotu")
            return
        self._start(order, lambda: self._initial_supplement(order, subject))

    async def on_zadanie_uzupelnienia(self, msg: ACLMessage) -> None:
        try:
            request = SupplementRequest.model_validate(msg.content)
        except ValueError:
            self._refuse(msg, "nieczytelna treść żądania")
            return
        request.initial = False  # whatever the content says, only the Nadzorca orders the initial supplement
        self._start(msg, lambda: self._cycle(request))

    async def on_zamkniecie_sesji(self, msg: ACLMessage) -> None:
        self.closing = msg
        self._cancel_work()

    async def on_przekazanie_materialow(self, msg: ACLMessage) -> None:
        """The Reviewer's ``agree``: the Werdykt is still to come."""

    async def on_prosba_o_materialy(self, msg: ACLMessage) -> None:
        self._ignore_late(msg)  # refuse or failure after the session was closed

    async def on_werdykt(self, msg: ACLMessage) -> None:
        self._ignore_late(msg)

    async def on_przekazanie_celui_materialow(self, msg: ACLMessage) -> None:
        self._ignore_late(msg)

    def shutdown(self) -> None:
        self._cancel_work()

    # -- orders and requests -----------------------------------------------

    def _start(self, order: ACLMessage, work: Callable[[], Awaitable[SupplementResult]]) -> None:
        if self.closing is not None:
            self._refuse(order, "sesja jest już zamknięta")
            return
        self._send(order.reply(Performative.AGREE))
        task = asyncio.create_task(self._complete(order, work))
        self._work.add(task)
        task.add_done_callback(self._work.discard)

    async def _complete(self, order: ACLMessage, work: Callable[[], Awaitable[SupplementResult]]) -> None:
        """Do the work and close the conversation; the requester waits, so an error is an answer too."""
        try:
            async with self._one_cycle:
                result = await work()
        except (ActorStoppedError, asyncio.CancelledError) as stop:
            # The cycle did not fail, so no WynikUzupełnienia. The runtime reports only messages
            # whose handler was interrupted, and the handler of this one has already returned.
            if self.closing is None:
                self.router.dead_letter(order, DeadLetterReason.ACTOR_STOPPED)
            if isinstance(stop, asyncio.CancelledError):
                raise
            return
        except Exception as error:  # noqa: BLE001 - see the docstring
            logger.warning("%s could not complete %s: %s", self.name, order.summary(), describe(error))
            result = SupplementResult(success=False, error=type(error).__name__)
        self._send(self.agent.result_message(order, result))

    async def _initial_supplement(self, order: ACLMessage, subject: str) -> SupplementResult:
        query = self.agent.materials_query(self.student, order.conversation_id)
        answer = await self._final_answer(query, timeout=None)  # a person: no time limit
        goal = str(answer.content.get("goal") or "").strip() or subject
        materials = [Material.model_validate(m) for m in answer.content.get("materials") or []]
        self.agent.kb.remember_goal(subject, goal)
        return await self._cycle(
            SupplementRequest(subject=subject, goal=goal, topic=goal, initial=True, course_materials=materials)
        )

    # -- CYKL --------------------------------------------------------------

    async def _cycle(self, request: SupplementRequest) -> SupplementResult:
        """:meth:`ResearcherAgent.run_cycle` with the Werdykt arriving as a message."""
        conversation_id = new_conversation_id(self.agent.session_id, "weryf")
        candidates = await self._find_candidates(request)
        cycle = SupplementCycle(request, candidates, max_attempts=self.agent.max_attempts)
        while (material := cycle.next_material()) is not None:
            try:
                verdict = await self._verify(material, request, conversation_id)
                if cycle.on_verdict(material, verdict):
                    revised = await asyncio.to_thread(self.agent.revise, material, verdict.justification)
                    cycle.on_revised(revised)
            except ActorStoppedError:
                raise
            except (AskTimeoutError, AskUndeliverableError) as error:
                cycle.on_failure(material, error)
                break  # the Reviewer is not there: the next material would only wait as long
            except Exception as error:  # noqa: BLE001 - this material could not be processed, try the next one
                cycle.on_failure(material, error)
        return self.agent.result(cycle)

    async def _find_candidates(self, request: SupplementRequest) -> list[Material]:
        """:meth:`ResearcherAgent.find_candidates` with the search in a thread. The knowledge base
        is read here, on the event loop: sessions share its connection and reads take no lock."""
        found = await asyncio.to_thread(self.agent.search_materials, request, SEARCH_LIMIT)
        candidates = self.agent.select_candidates(request, found)
        if self.agent.needs_wider_search(found, candidates):
            found += await asyncio.to_thread(self.agent.search_materials, request, WIDER_SEARCH_LIMIT)
            candidates = self.agent.select_candidates(request, found)
        return candidates

    async def _verify(self, material: Material, request: SupplementRequest, conversation_id: str) -> Verdict:
        message = self.agent.material_message(material, request, conversation_id, self.reviewer)
        return verdict_from_reply(await self._final_answer(message, timeout=self.verdict_timeout))

    # -- helpers -----------------------------------------------------------

    async def _final_answer(self, msg: ACLMessage, *, timeout: float | None) -> ACLMessage:
        """Ask and wait for the act that ends the exchange, whatever it is (``agree`` does not)."""
        answer = await self.ask(
            msg, timeout=timeout, accept=lambda reply: reply.performative is not Performative.AGREE
        )
        if answer.performative is not Performative.INFORM:
            logger.warning("%s got no result: %s", self.name, answer.summary())
            raise NotDoneError(answer.summary())
        return answer

    def _send(self, msg: ACLMessage) -> None:
        self.tell(msg.receiver, msg)

    def _refuse(self, msg: ACLMessage, reason: str) -> None:
        logger.warning("%s refuses %s: %s", self.name, msg.summary(), reason)
        self._send(msg.reply(Performative.REFUSE, {"reason": reason}))

    def _ignore_late(self, msg: ACLMessage) -> None:
        logger.info("%s ignores a late reply: %s", self.name, msg.summary())

    def _cancel_work(self) -> None:
        for task in self._work:
            task.cancel()
