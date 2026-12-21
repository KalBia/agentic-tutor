"""What the agents of one session have in common as actors.

The work an order starts runs in a task of its own instead of the message handler: an
actor runs one handler at a time, so ZamknięcieSesji would otherwise wait until the work
(a model call, a question to the student, a supplement cycle) is done.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

from agentic_tutor.acl import ACLMessage, GaiaProtocol, Performative
from agentic_tutor.agents.common import supplement_message
from agentic_tutor.llm import describe, error_name
from agentic_tutor.ontology import SupplementRequest, SupplementResult
from agentic_tutor.orchestrator import Actor, ActorStoppedError, DeadLetterReason, MessageRouter

MODEL_RETRY_PAUSES = (10.0, 30.0)
"""Seconds before the second and the third try of a model call. Remote models limit the
number of requests per minute, so trying again at once would only use up the limit."""

logger = logging.getLogger(__name__)

T = TypeVar("T")


class NotDoneError(RuntimeError):
    """The other agent answered with ``refuse`` or ``failure``; ``cause`` is the error it named."""

    def __init__(self, message: str, cause: str | None = None) -> None:
        super().__init__(message)
        self.cause = cause


class ModelFailedError(RuntimeError):
    """The model failed at every try; ``cause`` is the type of the last error."""

    def __init__(self, cause: str) -> None:
        super().__init__(cause)
        self.cause = cause


async def call_model(call: Callable[..., T], *args: object, pauses: tuple[float, ...] = MODEL_RETRY_PAUSES) -> T:
    """Run a blocking model call in a thread, with one more try after each of ``pauses``.

    Knowledge base reads must not be a part of ``call``: sessions share one connection
    and its reads take no lock, so they stay on the event loop.
    """
    for pause in (*pauses, None):
        try:
            return await asyncio.to_thread(call, *args)
        except Exception as error:
            logger.warning("Model call failed: %s", describe(error))
            if pause is None:
                raise ModelFailedError(type(error).__name__) from error
        await asyncio.sleep(pause)
    raise AssertionError("unreachable")


class SessionActor(Actor):
    """Base class: orders worked on in the background, one after another, until ZamknięcieSesji."""

    def __init__(self, name: str, router: MessageRouter) -> None:
        super().__init__(name, router)
        self.closing: ACLMessage | None = None
        self._work: set[asyncio.Task[None]] = set()
        self._one_at_a_time = asyncio.Lock()
        self._started: set[str | None] = set()  # reply_with of the orders taken so far

    async def on_zamkniecie_sesji(self, msg: ACLMessage) -> None:
        self.closing = msg
        self._cancel_work()

    def shutdown(self) -> None:
        self._cancel_work()

    # -- orders ------------------------------------------------------------

    def _start(
        self, order: ACLMessage, work: Callable[[], Awaitable[ACLMessage]], *, agree: bool = True
    ) -> None:
        """Begin ``work``; the message it returns ends the conversation of ``order``."""
        if not self._take(order):
            return
        if agree:
            self._send(order.reply(Performative.AGREE))
        task = asyncio.create_task(self._complete(order, work))
        self._work.add(task)
        task.add_done_callback(self._work.discard)

    def _take(self, order: ACLMessage) -> bool:
        """False for an order that must not be started: the session is closed, or it is a repeat."""
        if self.closing is not None:
            self._refuse(order, "sesja jest już zamknięta")
            return False
        if order.reply_with is not None and order.reply_with in self._started:  # a restarted Nadzorca may send its last order again
            logger.info("%s ignores a repeated order: %s", self.name, order.summary())
            return False
        self._started.add(order.reply_with)
        return True

    async def _complete(self, order: ACLMessage, work: Callable[[], Awaitable[ACLMessage]]) -> None:
        """Do the work and close the conversation; the other side waits, so an error is an answer too."""
        try:
            async with self._one_at_a_time:
                answer = await work()
        except (ActorStoppedError, asyncio.CancelledError) as stop:
            # The work did not fail, so there is no answer. The runtime reports only messages
            # whose handler was interrupted, and the handler of this one has already returned.
            if self.closing is None:
                self.router.dead_letter(order, DeadLetterReason.ACTOR_STOPPED)
            if isinstance(stop, asyncio.CancelledError):
                raise
            return
        except Exception as error:  # noqa: BLE001 - see the docstring
            logger.warning("%s could not complete %s: %s", self.name, order.summary(), describe(error))
            answer = self._failed(order, error)
        self._send(answer)

    def _failed(self, order: ACLMessage, error: Exception) -> ACLMessage:
        """The answer to an order whose work raised ``error``."""
        return order.reply(Performative.FAILURE, {"error": error_name(error)})

    # -- messages ----------------------------------------------------------

    async def _final_act(self, msg: ACLMessage, *, timeout: float | None = None) -> ACLMessage:
        """Ask and wait for the act that ends the exchange, whatever it is (``agree`` does not)."""
        return await self.ask(
            msg, timeout=timeout, accept=lambda reply: reply.performative is not Performative.AGREE
        )

    async def _result_of(self, msg: ACLMessage, *, timeout: float | None = None) -> ACLMessage:
        """Like :meth:`_final_act`, but only an ``inform`` is a result."""
        answer = await self._final_act(msg, timeout=timeout)
        if answer.performative is not Performative.INFORM:
            logger.warning("%s got no result: %s", self.name, answer.summary())
            raise NotDoneError(answer.summary(), answer.content.get("error"))
        return answer

    async def _supplement(
        self, researcher: str, request: SupplementRequest, session_id: str
    ) -> SupplementResult:
        """ŻądanieUzupełnienia . WynikUzupełnienia.

        No time limit: the Researcher always answers, and a limit would turn a slow cycle into
        a false "niepokryta". A ``refuse`` is not a failed supplement but an error, and so is a
        cycle in which nothing could be verified: whether there are materials is not known.
        """
        answer = await self._final_act(supplement_message(self.name, researcher, request, session_id))
        if answer.gaia_protocol is not GaiaProtocol.WYNIK_UZUPELNIENIA:
            raise NotDoneError(answer.summary())
        result = SupplementResult.model_validate(answer.content)
        if not result.success and result.error and not result.verdicts:
            raise NotDoneError(answer.summary(), result.error)
        return result

    async def handle(self, msg: ACLMessage) -> None:
        """Replies no ``ask`` waits for: an ``agree``, or an answer after ZamknięcieSesji."""
        if msg.in_reply_to is None:
            await super().handle(msg)
        elif msg.performative is not Performative.AGREE:
            logger.info("%s ignores a late reply: %s", self.name, msg.summary())

    def _send(self, msg: ACLMessage) -> None:
        self.tell(msg.receiver, msg)

    def _hand_over(self, msg: ACLMessage) -> None:
        """Send a message nobody answers, but without which the session cannot go on."""
        if not self.tell(msg.receiver, msg):
            raise NotDoneError(f"not delivered: {msg.summary()}")

    def _refuse(self, msg: ACLMessage, reason: str) -> None:
        logger.warning("%s refuses %s: %s", self.name, msg.summary(), reason)
        self._send(msg.reply(Performative.REFUSE, {"reason": reason}))

    def _cancel_work(self) -> None:
        for task in self._work:
            task.cancel()
