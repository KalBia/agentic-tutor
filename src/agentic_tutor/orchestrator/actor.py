"""Actor base class: receive loop, handler dispatch, ask/reply (building block 3).

An actor owns a mailbox and runs in one task. Its loop takes one message at a
time; a reply to a pending :meth:`Actor.ask` resolves that ask, anything else is
dispatched to a handler method named after the Gaia protocol
(``on_przekazanie_materialow`` for ``PrzekazanieMateriałów``) or, when no such
method exists, to :meth:`Actor.handle`.

A handler runs in its own task so that the loop keeps receiving while the
handler is waiting (for an ``ask`` reply, an LLM call, ...). Only one handler
runs at a time, so an actor still processes its mail strictly in order: any
other message that arrives meanwhile is held until the handler returns. A
handler that raises does not kill the task silently: the loop exits with
:class:`ActorFailure`, which the supervisor (:mod:`.supervision`) turns into a
restart or an escalation.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import unicodedata
import uuid
from collections import deque
from collections.abc import Callable
from typing import Protocol

from agentic_tutor.acl import ACLMessage, GaiaProtocol
from agentic_tutor.orchestrator.mailbox import Mailbox, MailboxClosedError
from agentic_tutor.orchestrator.router import ActorRef, DeadLetterReason, MessageRouter

DEFAULT_ASK_TIMEOUT = 30.0
"""Seconds an :meth:`Actor.ask` waits for a reply unless told otherwise."""

_logger = logging.getLogger(__name__)


class ReplyFilter(Protocol):
    """Decides whether a reply is the one an :meth:`Actor.ask` waits for."""

    def __call__(self, msg: ACLMessage) -> bool: ...


_POLISH_LETTERS = str.maketrans({"ł": "l", "Ł": "L"})


class ActorFailure(Exception):
    """A handler of :attr:`actor_name` raised while processing :attr:`message`.

    Raised by :meth:`Actor.run` after the actor has stopped; ``error`` is the
    original exception.
    """

    def __init__(self, actor_name: str, message: ACLMessage | None, error: BaseException) -> None:
        super().__init__(f"actor {actor_name!r} failed on {message.summary() if message else 'startup'}")
        self.actor_name = actor_name
        self.message = message
        self.error = error


class AskTimeoutError(TimeoutError):
    """No reply to :attr:`request` arrived within the timeout."""

    def __init__(self, request: ACLMessage, timeout: float | None) -> None:
        super().__init__(f"no reply to {request.summary()} (reply_with={request.reply_with!r})")
        self.request = request
        self.timeout = timeout


class AskUndeliverableError(RuntimeError):
    """The request was dead-lettered by the router (unknown or closed receiver)."""

    def __init__(self, request: ACLMessage) -> None:
        super().__init__(f"request was not delivered: {request.summary()}")
        self.request = request


class ActorStoppedError(RuntimeError):
    """A pending :meth:`Actor.ask` was aborted because the actor stopped."""

    def __init__(self, actor_name: str) -> None:
        super().__init__(f"actor {actor_name!r} stopped before a reply arrived")
        self.actor_name = actor_name


def handler_name(gaia_protocol: GaiaProtocol | str) -> str:
    """Handler method name for a Gaia protocol, e.g. ``PrzekazanieMateriałów`` ->
    ``"on_przekazanie_materialow"``, ``ProśbaOMateriały`` -> ``"on_prosba_o_materialy"``
    (snake case, Polish diacritics dropped).
    """
    value = gaia_protocol.value if isinstance(gaia_protocol, GaiaProtocol) else str(gaia_protocol)
    # NFD splits e.g. "ó" into "o" + accent; "ł" is a letter of its own, so map it by hand.
    value = value.translate(_POLISH_LETTERS)
    plain = "".join(
        char for char in unicodedata.normalize("NFD", value) if not unicodedata.combining(char)
    )
    # A word starts at a capital after a lower-case letter or digit, or at the last
    # capital of a run ("ProsbaOMaterialy" -> "Prosba_O_Materialy").
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", plain)
    return "on_" + words.lower()


class Actor:
    """Base class of a message-driven agent.

    Subclasses define what to do with messages, the base class does the rest::

        class Echo(Actor):
            async def on_pytanie(self, msg: ACLMessage) -> None:
                self.ref(msg.sender).send(msg.reply(Performative.INFORM, {"echo": msg.content}))

    Messages are processed one at a time, in arrival order. The router, mailbox
    and name are set by the supervisor that starts the actor.
    """

    def __init__(self, name: str, router: MessageRouter, *, mailbox: Mailbox | None = None) -> None:
        self.name = name
        self.router = router
        self.mailbox = mailbox if mailbox is not None else Mailbox()
        self._pending: dict[str, asyncio.Future[ACLMessage]] = {}
        self._accept: dict[str, ReplyFilter] = {}  # reply_with -> filter of the pending ask
        self._held: deque[ACLMessage] = deque()
        self._handler: asyncio.Task[None] | None = None
        self._failure: ActorFailure | None = None
        self._stopping = False
        self._running = False

    # -- lifecycle ---------------------------------------------------------

    async def startup(self) -> None:
        """Hook run once before the first message is taken (open resources here)."""

    def shutdown(self) -> None:
        """Hook run when the actor stops for any reason. Must be quick and not await."""

    def request_stop(self) -> None:
        """Ask the actor to stop after the message it is processing (idempotent).

        The mailbox is closed, so no new message is accepted; a reply can then
        no longer arrive, so pending :meth:`ask` calls fail at once with
        :class:`ActorStoppedError`. Messages the actor has not processed are
        left for whoever restarts or stops it (see :meth:`unprocessed`).
        """
        self._stopping = True
        self.mailbox.close()
        self._fail_pending()

    def unprocessed(self) -> list[ACLMessage]:
        """Take the messages this actor received but did not process, oldest first.

        Called by the supervisor when the actor is stopped or replaced, so the
        messages are dead-lettered or handed to the next instance. They are
        removed from the actor, so a second call does not return them again.
        """
        held, self._held = list(self._held), deque()
        return held + self.mailbox.drain()

    def _fail_pending(self) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(ActorStoppedError(self.name))
        self._pending.clear()

    @property
    def stopping(self) -> bool:
        """True once :meth:`request_stop` was called."""
        return self._stopping

    @property
    def idle(self) -> bool:
        """True when no message is being processed and none is waiting."""
        return self._handler is None and not self._held and self.mailbox.size == 0

    async def run(self) -> None:
        """Receive and dispatch messages until stopped; the supervisor's entry point.

        Returns normally when the actor is stopped (or its mailbox is closed by
        someone else and drained). Raises :class:`ActorFailure` if ``startup()``
        or a handler raised, or ``asyncio.CancelledError`` if the task running
        it was cancelled.
        """
        if self._running:
            raise RuntimeError(f"actor {self.name!r} is already running")
        self._running = True
        try:
            try:
                await self.startup()
            except Exception as error:
                raise ActorFailure(self.name, None, error) from error
            await self._loop()
            if self._failure is not None:
                raise self._failure from self._failure.error
        finally:
            await self._cleanup()
            self._running = False

    # -- messaging ---------------------------------------------------------

    def ref(self, name: str) -> ActorRef:
        """Address of the agent called ``name`` (``self.ref(name).send(msg)``)."""
        return ActorRef(self.router, name)

    def tell(self, to: str, msg: ACLMessage) -> bool:
        """Send ``msg`` to agent ``to`` without waiting for a reply.

        Returns False (and dead-letters the message) if ``to`` is unknown or closed.
        """
        return self.ref(to).send(msg)

    async def ask(
        self,
        msg: ACLMessage,
        timeout: float | None = DEFAULT_ASK_TIMEOUT,
        accept: ReplyFilter | None = None,
    ) -> ACLMessage:
        """Send ``msg`` and await the reply to it.

        The request is sent as this actor and its ``reply_with`` correlates the
        reply (``in_reply_to``). Without ``accept`` the first reply ends the
        wait. In FIPA-Request that is the ``agree``, so pass for example
        ``accept=lambda r: r.performative is Performative.INFORM`` to wait for the
        result; a reply that ``accept`` rejects is handled like an ordinary
        message once the calling handler returns.

        While waiting, the actor keeps receiving: the reply resolves this call,
        other messages go to the normal handlers (after the calling handler
        returns, since one handler runs at a time).
        Requires this actor's :meth:`run` loop to be running, which is the case
        inside a handler of a supervised actor. Do not ``ask`` an agent that
        has to ``ask`` this actor back to answer: both would wait for each other
        and time out.

        Raises:
            AskTimeoutError: if no reply arrives within ``timeout`` seconds
                (``None`` waits forever).
            AskUndeliverableError: if the router dead-lettered the request.
            ActorStoppedError: if this actor stopped while waiting.
        """
        if msg.reply_with is None:
            msg = msg.model_copy(update={"reply_with": f"msg-{uuid.uuid4().hex[:8]}"})
        if msg.sender != self.name:
            msg = msg.model_copy(update={"sender": self.name})
        key = msg.reply_with
        future: asyncio.Future[ACLMessage] = asyncio.get_running_loop().create_future()
        self._pending[key] = future
        if accept is not None:
            self._accept[key] = accept
        try:
            if not self.router.send(msg):
                raise AskUndeliverableError(msg)
            try:
                return await asyncio.wait_for(future, timeout)
            except TimeoutError:
                raise AskTimeoutError(msg, timeout) from None
        finally:
            # Whatever happens, the correlation entry goes away with the call.
            self._pending.pop(key, None)
            self._accept.pop(key, None)

    # -- extension points --------------------------------------------------

    async def handle(self, msg: ACLMessage) -> None:
        """Fallback for messages without a protocol-specific handler.

        The default dead-letters the message as ``unhandled`` so that it is not
        lost silently; subclasses override this to react to every protocol.
        """
        self.router.dead_letter(msg, DeadLetterReason.UNHANDLED)
        _logger.warning("%s has no handler for %s", self.name, msg.gaia_protocol.value)

    # -- internals ---------------------------------------------------------

    async def _loop(self) -> None:
        while not self._stopping:
            if self._handler is None:
                if not await self._take_next():
                    return
            else:
                await self._wait_for_handler()

    async def _take_next(self) -> bool:
        """Take the next message and act on it; return False when no more can come."""
        if self._held:
            msg = self._held.popleft()
        else:
            try:
                msg = await self.mailbox.receive()
            except MailboxClosedError:
                return False
        if not self._resolve_if_reply(msg):
            self._handler = asyncio.create_task(self._process(msg))
        return True

    async def _wait_for_handler(self) -> None:
        """Wait for the running handler while still reading replies from the mailbox.

        Any other message that arrives meanwhile is held and processed next,
        so messages are still handled one at a time and in order.
        """
        handler = self._handler
        assert handler is not None
        mailbox_open = True
        while not handler.done():
            receiving = asyncio.ensure_future(self.mailbox.receive())
            try:
                await asyncio.wait({receiving, handler}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                # Also when this task is cancelled: a receive left behind would take
                # the next message from the mailbox and lose it.
                if not receiving.done():
                    receiving.cancel()  # it has not returned, so no message is lost
                    await asyncio.gather(receiving, return_exceptions=True)
                if receiving.done() and not receiving.cancelled():
                    mailbox_open = self._consume(receiving)  # a message is held, not lost
            if not mailbox_open and not handler.done():
                await asyncio.wait({handler})  # nothing more can arrive
        self._handler = None
        self._collect(handler)
        if self._failure is not None:
            raise self._failure from self._failure.error

    def _consume(self, receiving: asyncio.Future[ACLMessage]) -> bool:
        """Use the result of a finished ``receive()``; return False if the mailbox is closed."""
        try:
            msg = receiving.result()
        except MailboxClosedError:
            return False
        if not self._resolve_if_reply(msg):
            self._held.append(msg)
        return True

    def _resolve_if_reply(self, msg: ACLMessage) -> bool:
        """Hand ``msg`` to the ``ask`` waiting for it; return False if none is."""
        future = self._pending.get(msg.in_reply_to)
        if future is None or future.done():
            return False
        accept = self._accept.get(msg.in_reply_to)
        if accept is not None and not accept(msg):
            return False  # answers the same request, but is not the reply this ask waits for
        future.set_result(msg)
        return True

    async def _process(self, msg: ACLMessage) -> None:
        try:
            handler: Callable[[ACLMessage], object] = getattr(
                self, handler_name(msg.gaia_protocol), None
            ) or self.handle
            result = handler(msg)
            if inspect.isawaitable(result):
                await result
        except asyncio.CancelledError:
            self.router.dead_letter(msg, DeadLetterReason.ACTOR_CANCELLED)
            raise
        except ActorStoppedError:
            # An ask aborted by request_stop(): the actor is being stopped, this is no failure.
            self.router.dead_letter(msg, DeadLetterReason.ACTOR_STOPPED)
        except Exception as error:  # noqa: BLE001 - the actor boundary: any handler error is a failure
            self.router.dead_letter(msg, DeadLetterReason.ACTOR_FAILED)
            self._failure = ActorFailure(self.name, msg, error)

    def _collect(self, task: asyncio.Task[None]) -> None:
        """Read the outcome of a finished handler task."""
        if task.cancelled():
            return
        error = task.exception()  # marks the exception as retrieved
        if error is not None and self._failure is None:
            # A BaseException that _process does not catch.
            self._failure = ActorFailure(self.name, None, error)

    async def _cleanup(self) -> None:
        task, self._handler = self._handler, None
        if task is not None:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._fail_pending()
        try:
            self.shutdown()
        except Exception:
            _logger.exception("shutdown() of actor %r failed", self.name)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.name!r})"
