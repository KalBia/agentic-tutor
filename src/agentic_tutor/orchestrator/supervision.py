"""Supervision tree: restart failing actors within a budget, escalate beyond it (building block 4).

An :class:`ActorSupervisor` is a tree node. It owns child actors (started each
as an asyncio task) and, optionally, child supervisors. When an actor fails
(its :meth:`~agentic_tutor.orchestrator.actor.Actor.run` raises
:class:`~agentic_tutor.orchestrator.actor.ActorFailure`) the node builds a
fresh instance, with state reset, and restarts it. Restarts are limited by a
:class:`RestartPolicy` (so many within so many seconds); past the limit the
node gives up: it stops its subtree and reports the failure to its parent,
which applies its own policy to the *node*. The root node is the
:class:`ActorSystem`, which stops the whole tree instead of escalating.

An independent node (``add_supervisor(name, on_end=...)``) is the exception: when it gives
up, only its own subtree stops. Sessions are such nodes, so that one failing session does
not take the others with it.

Stopping is graceful: every actor is asked to finish the message it is
processing, and only actors still busy after the grace period are cancelled.
A handler that is waiting in :meth:`~agentic_tutor.orchestrator.actor.Actor.ask`
gets no grace: the actor's mailbox is closed, so the reply could not arrive,
and the ask fails at once with ``ActorStoppedError``.
``async with ActorSystem() as system:`` guarantees that no task survives the
block.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Self, cast

from agentic_tutor.acl import ACLMessage
from agentic_tutor.orchestrator.actor import Actor, ActorFailure
from agentic_tutor.orchestrator.router import (
    DeadLetter,
    DeadLetterReason,
    MessageLog,
    MessageRouter,
)

DEFAULT_STOP_TIMEOUT = 5.0
"""Seconds a stopped actor gets to finish its current message before it is cancelled."""

_logger = logging.getLogger(__name__)

OnEnd = Callable[["ActorSupervisor"], None]
"""Called with an independent node that has stopped, for whatever reason."""

ActorFactory = Callable[[], Actor]
"""Builds one actor instance; called again on every restart, so it must return a fresh object."""


@dataclass(frozen=True)
class RestartPolicy:
    """At most ``max_restarts`` restarts of one child within ``window`` seconds."""

    max_restarts: int = 3
    window: float = 10.0


@dataclass
class _ActorChild:
    """One actor slot of a node: how to build it, its budget, the current instance and task."""

    name: str
    make: ActorFactory
    policy: RestartPolicy
    instance: Actor | None = None
    task: asyncio.Task[None] | None = None
    restarts: list[float] = field(default_factory=list)


def _within_budget(restarts: list[float], policy: RestartPolicy) -> bool:
    """Count one restart against ``policy``; return False if the budget is used up.

    ``restarts`` keeps every restart so far; only those inside the window count.
    """
    now = time.monotonic()
    recent = sum(1 for stamp in restarts if now - stamp < policy.window)
    if recent >= policy.max_restarts:
        return False
    restarts.append(now)
    return True


class ActorSupervisor:
    """A node of the supervision tree: owns and monitors child actors.

    ``policy`` is the default restart policy for children spawned without an
    explicit one and for child supervisors that give up; it may be changed
    before children are spawned.
    """

    def __init__(
        self,
        name: str,
        router: MessageRouter,
        *,
        policy: RestartPolicy | None = None,
        parent: ActorSupervisor | None = None,
        stop_timeout: float = DEFAULT_STOP_TIMEOUT,
        on_end: OnEnd | None = None,
    ) -> None:
        self.name = name
        self.router = router
        self.policy = policy if policy is not None else RestartPolicy()
        self.stop_timeout = stop_timeout
        self.parent = parent
        self._on_end = on_end
        self._actors: dict[str, _ActorChild] = {}
        self._nodes: dict[str, ActorSupervisor] = {}
        self._node_restarts: dict[str, list[float]] = {}
        self._stopping = False
        self._failure: ActorFailure | None = None
        self._escalation: asyncio.Task[None] | None = None
        self._done = asyncio.Event() if parent is None else None

    # -- building the tree -------------------------------------------------

    def spawn(
        self,
        name: str,
        factory: ActorFactory | type[Actor],
        *args: object,
        policy: RestartPolicy | None = None,
        **kwargs: object,
    ) -> Actor:
        """Start an actor called ``name`` under this node and return its (first) instance.

        ``factory`` is either an :class:`Actor` subclass, called as
        ``factory(name, router, *args, **kwargs)``, or a zero-argument callable
        returning an actor with that name. It is called again for every
        restart, so each instance starts with fresh state. The actor's mailbox
        is registered before this method returns, so it can be sent to at once.
        """
        self._check_new_child(name)
        if isinstance(factory, type):
            if not issubclass(factory, Actor):
                raise TypeError(f"{factory!r} is not an Actor subclass")
            cls = cast(type[Actor], factory)

            def make() -> Actor:
                return cls(name, self.router, *args, **kwargs)

        else:
            if args or kwargs:
                raise TypeError("extra arguments are only allowed with an Actor subclass")
            make = cast(ActorFactory, factory)
        child = _ActorChild(name=name, make=make, policy=policy or self.policy)
        self._instantiate(child)  # may reject the actor: nothing is recorded before that
        self._actors[name] = child
        self._start(child)
        return cast(Actor, child.instance)

    def add_supervisor(self, name: str, *, on_end: OnEnd | None = None) -> ActorSupervisor:
        """Add a child supervisor node; its children are spawned on the returned node.

        With ``on_end`` the node is independent. When it gives up, or after :meth:`retire`, it
        is not restarted and nothing is escalated: it is stopped, leaves the tree and is
        passed to ``on_end`` (:attr:`failure` tells why it gave up).
        """
        self._check_new_child(name)
        node = ActorSupervisor(
            name,
            self.router,
            policy=self.policy,
            parent=self,
            stop_timeout=self.stop_timeout,
            on_end=on_end,
        )
        self._nodes[name] = node
        return node

    def _check_new_child(self, name: str) -> None:
        if self._stopping:
            raise RuntimeError(f"supervisor {self.name!r} is stopped")
        if name in self._actors or name in self._nodes:
            raise ValueError(f"{name!r} is already a child of supervisor {self.name!r}")

    # -- inspection --------------------------------------------------------

    @property
    def failure(self) -> ActorFailure | None:
        """The failure that made this node give up, or None."""
        return self._failure

    @property
    def stopping(self) -> bool:
        """True once this node (or an ancestor) started stopping."""
        return self._stopping

    def actor_names(self) -> list[str]:
        """Names of the actors directly under this node."""
        return list(self._actors)

    def supervisor_names(self) -> list[str]:
        """Names of the child supervisors of this node."""
        return list(self._nodes)

    def instance(self, name: str) -> Actor | None:
        """The current instance of actor ``name`` anywhere in this subtree (or None).

        After a restart this is a different object than the one ``spawn`` returned.
        """
        child = self._actors.get(name)
        if child is not None:
            return child.instance
        for node in self._nodes.values():
            found = node.instance(name)
            if found is not None:
                return found
        return None

    def running(self, name: str) -> bool:
        """True while actor ``name`` has a live task."""
        child = self._actors.get(name)
        if child is not None:
            task = child.task
            return task is not None and not task.done()
        return any(node.running(name) for node in self._nodes.values())

    def restarts(self, name: str) -> int:
        """How many times actor ``name`` (or child supervisor ``name``) was restarted."""
        child = self._actors.get(name)
        if child is not None:
            return len(child.restarts)
        if name in self._node_restarts:
            return len(self._node_restarts[name])
        return sum(node.restarts(name) for node in self._nodes.values())

    # -- stopping ----------------------------------------------------------

    async def stop(self, timeout: float | None = None) -> None:
        """Stop this node and its subtree gracefully; safe to call more than once.

        Every actor gets up to ``timeout`` seconds (default: the system's
        ``stop_timeout``) to finish the message it is processing, then its task
        is cancelled. A pending ``ask`` fails at once (see the module docstring).
        Messages an actor did not reach are dead-lettered with reason
        ``actor-stopped``, each once, however often ``stop`` is called.
        """
        await self._stop_children(self.stop_timeout if timeout is None else timeout)
        if self._done is not None:
            self._done.set()

    def retire(self) -> None:
        """Stop this node as soon as its actors have read their mail (or after ``stop_timeout``).

        Returns at once, so an actor of the node may call it from its handler.
        """
        if not self._stopping and self._escalation is None:
            self._escalation = asyncio.create_task(self._retire(), name=f"retire:{self.name}")

    async def _retire(self) -> None:
        deadline = time.monotonic() + self.stop_timeout
        while self._busy() and time.monotonic() < deadline:
            await asyncio.sleep(0.005)
        await self._stop_children(self.stop_timeout)

    def _busy(self) -> bool:
        return any(
            self.running(name) and not self._actor(name).idle for name in self._actors
        ) or any(node._busy() for node in self._nodes.values())

    def _begin_stop(self) -> None:
        self._stopping = True
        for name in self._actors:
            self._actor(name).request_stop()
        for node in self._nodes.values():
            node._begin_stop()

    async def _stop_children(self, timeout: float) -> None:
        """Graceful stop in three steps: request, wait up to ``timeout``, cancel."""
        self._begin_stop()
        tasks = self._pending_tasks()
        if tasks:
            await asyncio.wait(tasks, timeout=timeout)
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self._finalize()

    def _pending_tasks(self) -> list[asyncio.Task[None]]:
        """Live tasks of this subtree; a node never waits on itself."""
        current = asyncio.current_task()
        live = [
            child.task
            for child in self._actors.values()
            if child.task is not None and not child.task.done()
        ]
        if self._escalation is not None and not self._escalation.done():
            live.append(self._escalation)
        for node in self._nodes.values():
            live.extend(node._pending_tasks())
        return [task for task in live if task is not current]

    def _finalize(self) -> None:
        """Dead-letter unreached mail and unregister every actor of the subtree."""
        for name in self._actors:
            child = self._actors[name]
            if child.instance is None:  # its factory failed while it was being restarted
                self.router.unregister(name)
                child.task = None
                continue
            actor = self._actor(name)
            actor.request_stop()
            for msg in actor.unprocessed():
                self.router.dead_letter(msg, DeadLetterReason.ACTOR_STOPPED)
            if self.router.lookup(name) is actor.mailbox:
                self.router.unregister(name)
            self._actors[name].task = None
        self._escalation = None
        for node in list(self._nodes.values()):
            node._finalize()
        if self._on_end is not None and self.parent is not None:
            self._leave(self.parent, self._on_end)

    def _leave(self, parent: ActorSupervisor, on_end: OnEnd) -> None:
        if parent._nodes.pop(self.name, None) is None:
            return  # stopped once already
        try:
            on_end(self)
        except Exception:
            _logger.exception("on_end of supervisor %r failed", self.name)

    # -- monitoring --------------------------------------------------------

    def _actor(self, name: str) -> Actor:
        return cast(Actor, self._actors[name].instance)

    def _instantiate(self, child: _ActorChild) -> None:
        """Build a fresh instance of ``child`` and register its mailbox."""
        actor = child.make()
        if actor.name != child.name:
            raise ValueError(f"actor built for {child.name!r} is called {actor.name!r}")
        self.router.register(child.name, actor.mailbox)
        child.instance = actor

    def _start(self, child: _ActorChild) -> None:
        child.task = asyncio.create_task(self._monitor(child), name=f"actor:{child.name}")

    async def _monitor(self, child: _ActorChild) -> None:
        while True:
            try:
                await cast(Actor, child.instance).run()
            except ActorFailure as failure:
                if not self._child_failed(child.name, failure):
                    return
            else:  # stopped, or mailbox closed and drained: nothing left to supervise
                return

    def _child_failed(self, name: str, failure: ActorFailure) -> bool:
        """Handle a failed actor; return True if it was restarted."""
        child = self._actors[name]
        if self._stopping or self._failure is not None:
            return False
        if not _within_budget(child.restarts, child.policy):
            _logger.error("actor %r failed once too often: %s", name, failure)
            self._escalate(name, failure)
            return False
        _logger.warning(
            "actor %r failed (%s); restart %d of %d",
            name, failure, len(child.restarts), child.policy.max_restarts,
        )
        try:
            self._restart(name)
        except Exception as error:
            _logger.exception("actor %r could not be restarted", name)
            self._escalate(name, ActorFailure(name, failure.message, error))
            return False
        return True

    def _restart(self, name: str) -> None:
        """Replace the actor with a fresh instance; mail it had not read is re-queued."""
        child = self._actors[name]
        old = self._actor(name)
        old.mailbox.close()
        undelivered = old.unprocessed()
        self.router.unregister(name)
        self._instantiate(child)
        fresh = self._actor(name)
        for msg in undelivered:
            fresh.mailbox.send(msg)

    def _escalate(self, name: str, failure: ActorFailure) -> None:
        """Give up on ``name``: stop the subtree and report to the parent (in a task)."""
        if self._failure is not None or self._escalation is not None:
            return
        self._failure = failure
        self._escalation = asyncio.create_task(self._give_up(), name=f"escalate:{self.name}")

    async def _give_up(self) -> None:
        await self._stop_children(self.stop_timeout)
        failure = cast(ActorFailure, self._failure)
        if self.parent is None:
            _logger.error("supervision tree gave up (%s); the whole tree is stopped", failure)
            cast(asyncio.Event, self._done).set()
        elif self._on_end is not None:
            _logger.error("supervisor %r gave up (%s); the others go on", self.name, failure)
        else:
            _logger.error(
                "supervisor %r gave up (%s); escalating to %r",
                self.name, failure, self.parent.name,
            )
            self.parent._node_failed(self, failure)

    def _node_failed(self, node: ActorSupervisor, failure: ActorFailure) -> None:
        """A child supervisor gave up: restart it as a whole, or escalate."""
        if self._stopping or self._failure is not None:
            return
        if not _within_budget(self._node_restarts.setdefault(node.name, []), self.policy):
            self._escalate(node.name, failure)
            return
        _logger.warning("restarting supervisor %r", node.name)
        node._reset()
        try:
            node._start_all()
        except Exception as error:
            _logger.exception("supervisor %r could not be restarted", node.name)
            self._escalate(node.name, ActorFailure(node.name, failure.message, error))

    def _reset(self) -> None:
        self._stopping = False
        self._failure = None
        for child in self._actors.values():
            child.restarts.clear()

    def _start_all(self) -> None:
        for child in self._actors.values():
            self._instantiate(child)
            self._start(child)
        for node in self._nodes.values():
            node._reset()
            node._start_all()


class ActorSystem(ActorSupervisor):
    """Root of the supervision tree, owning the :class:`MessageRouter`.

    Use as an async context manager; on exit every actor is stopped gracefully
    and no task is left running::

        async with ActorSystem() as system:
            system.spawn("Nadzorca-s1", SupervisorAgent)
            ...
        records = system.message_log.export()  # still readable after exit
    """

    def __init__(
        self,
        *,
        name: str = "root",
        policy: RestartPolicy | None = None,
        stop_timeout: float = DEFAULT_STOP_TIMEOUT,
    ) -> None:
        super().__init__(name, MessageRouter(), policy=policy, stop_timeout=stop_timeout)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.stop()

    @property
    def message_log(self) -> MessageLog:
        """Log of every routed message, readable after the system has stopped."""
        return self.router.message_log

    @property
    def dead_letters(self) -> list[DeadLetter]:
        """Messages that were not processed, with the reason."""
        return self.router.dead_letters

    def broadcast(
        self, msg_factory: Callable[[str], ACLMessage], *, exclude: Iterable[str] = ()
    ) -> list[str]:
        """Send a message to every registered agent in the system except ``exclude``.

        ``msg_factory(name)`` builds the message for agent ``name``. Returns
        the names messaged, in registration order.
        """
        return self.router.broadcast(msg_factory, exclude=exclude)

    async def wait(self) -> ActorFailure | None:
        """Await until the system gives up or is stopped.

        Returns the :class:`ActorFailure` the tree gave up on, or None when the
        system was stopped normally. Does not return while the system runs.
        """
        await cast(asyncio.Event, self._done).wait()
        return self._failure
