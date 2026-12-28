"""Reviewer as an actor: the RECENZENT role over messages (Report B, 10.1.5 and 11.1).

One instance per subject, shared by all sessions, so it is no
:class:`~agentic_tutor.agents.session_actor.SessionActor` and gets no ZamknięcieSesji.
A request is verified in the message handler itself: an actor runs one handler at a time,
so the mailbox is the queue of decision D4 and writes to BWB never interleave.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable

from agentic_tutor.acl import ACLMessage, GaiaProtocol, Performative
from agentic_tutor.agents.reviewer import ReviewerAgent
from agentic_tutor.llm import describe
from agentic_tutor.ontology import Fragment, Material
from agentic_tutor.orchestrator import Actor, MessageRouter

logger = logging.getLogger(__name__)


class ReviewerActor(Actor):
    def __init__(self, name: str, router: MessageRouter, agent: ReviewerAgent) -> None:
        super().__init__(name, router)
        self.agent = agent

    async def on_przekazanie_materialow(self, msg: ACLMessage) -> None:
        topic = str(msg.content.get("topic") or "")
        goal = str(msg.content.get("goal") or "") or topic
        try:
            material = Material.model_validate(msg.content.get("material"))
        except ValueError:
            material = None
        if material is None or not goal or not material.source:
            self._refuse(msg, "nieczytelny materiał albo brak celu nauki")
            return
        try:
            withdrawn = self.agent.is_withdrawn(material)
        except Exception as error:  # noqa: BLE001 - see _answer
            self._send(self._failure_reply(msg, error, GaiaProtocol.WERDYKT))
            return
        if withdrawn:
            self._send(self.agent.withdrawn_message(msg))
            return
        await self._answer(msg, self._verify(msg, material, goal, topic or goal), GaiaProtocol.WERDYKT)

    async def on_zgloszenie_niespojnosci(self, msg: ACLMessage) -> None:
        fragment_id, description = msg.content.get("fragment_id"), msg.content.get("description")
        if not (isinstance(fragment_id, str) and isinstance(description, str) and description.strip()):
            self._refuse(msg, "zgłoszenie nie wskazuje fragmentu albo nie opisuje niespójności")
            return
        try:
            fragment = self.agent.reported_fragment(fragment_id)
        except Exception as error:  # noqa: BLE001 - see _answer
            self._send(self._failure_reply(msg, error, GaiaProtocol.WYNIK_PONOWNEJ_WERYFIKACJI))
            return
        if fragment is None:
            self._send(self.agent.no_fragment_message(msg))
            return
        await self._answer(
            msg, self._review(msg, fragment, description), GaiaProtocol.WYNIK_PONOWNEJ_WERYFIKACJI
        )

    async def _verify(self, msg: ACLMessage, material: Material, goal: str, topic: str) -> ACLMessage:
        reference = self.agent.reference(material)
        review = await asyncio.to_thread(self.agent.assess, material, goal, topic, reference)
        return self.agent.verdict_message(msg, self.agent.record(material, review))

    async def _review(self, msg: ACLMessage, fragment: Fragment, description: str) -> ACLMessage:
        assessment = await asyncio.to_thread(self.agent.reassess, fragment, description)
        outcome = self.agent.record_review(fragment, assessment)
        return self.agent.review_message(msg, fragment, outcome, assessment)

    async def _answer(self, msg: ACLMessage, work: Awaitable[ACLMessage], result: GaiaProtocol) -> None:
        """``agree``, then the result. ``failure`` means the verification could not be done (11.1);
        there is no second try here, because the Researcher counts such failures itself."""
        self._send(msg.reply(Performative.AGREE))
        try:
            answer = await work
        except Exception as error:  # noqa: BLE001 - the other side waits, so an error is an answer too
            answer = self._failure_reply(msg, error, result)
        self._send(answer)

    def _failure_reply(self, msg: ACLMessage, error: Exception, result: GaiaProtocol) -> ACLMessage:
        logger.warning("%s could not complete %s: %s", self.name, msg.summary(), describe(error))
        return msg.reply(Performative.FAILURE, {"error": type(error).__name__}, gaia_protocol=result)

    def _send(self, msg: ACLMessage) -> None:
        self.tell(msg.receiver, msg)

    def _refuse(self, msg: ACLMessage, reason: str) -> None:
        logger.warning("%s refuses %s: %s", self.name, msg.summary(), reason)
        self._send(msg.reply(Performative.REFUSE, {"reason": reason}))
