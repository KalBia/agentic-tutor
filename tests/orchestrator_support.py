"""Shared helpers of the actor tests (message builder, scripted partner, leak check, polling)."""

from __future__ import annotations

import asyncio
import threading
import uuid
from collections.abc import Callable, Iterable

from agentic_tutor.acl import ACLMessage, GaiaProtocol, InteractionProtocol, Performative
from agentic_tutor.orchestrator import DEFAULT_ASK_TIMEOUT, Actor, ActorSystem


def msg(
    receiver: str,
    sender: str = "tester",
    gaia_protocol: GaiaProtocol = GaiaProtocol.PYTANIE,
    content: dict | None = None,
    **fields: object,
) -> ACLMessage:
    """A request-looking ACL message; ``fields`` override any envelope field."""
    return ACLMessage(
        performative=Performative.QUERY_REF,
        sender=sender,
        receiver=receiver,
        protocol=InteractionProtocol.FIPA_QUERY,
        gaia_protocol=gaia_protocol,
        conversation_id=f"conv-{uuid.uuid4().hex[:6]}",
        content=content or {},
        **fields,  # type: ignore[arg-type]
    )


def reply_to(request: ACLMessage, content: dict | None = None) -> ACLMessage:
    """An ``inform`` answering ``request``, sent by the receiver of ``request``."""
    return request.reply(Performative.INFORM, content or {})


async def wait_until(predicate: Callable[[], object], timeout: float = 2.0) -> None:
    """Poll ``predicate`` until true; fail the test after ``timeout`` seconds."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition was not met in time")
        await asyncio.sleep(0.001)


async def all_read(system: ActorSystem, partners: Iterable[Scripted]) -> None:
    """Wait until the partners have read everything sent to them so far. Actors take turns, so
    one of them having got the last message says nothing about the others."""

    def sent(name: str) -> int:
        return sum(r.delivered and r.message.receiver == name for r in system.message_log)

    await wait_until(lambda: all(len(p.received) >= sent(p.name) for p in partners))


async def assert_no_leaked_tasks() -> None:
    """Fail if any asyncio task other than the calling one is still alive."""
    await asyncio.sleep(0)  # let cancelled tasks finish
    others = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
    assert others == [], f"tasks left running: {others}"


class Scripted(Actor):
    """Records its mail and answers with the acts of ``script``; None means silence."""

    def __init__(self, name, router, script=()):
        super().__init__(name, router)
        self.script = list(script)
        self.received: list[ACLMessage] = []

    async def handle(self, msg):
        self.received.append(msg)
        step = self.script.pop(0) if self.script else None
        if step is not None:
            for answer in step(msg):
                self.tell(msg.sender, answer)


def act(performative):
    return lambda msg: [msg.reply(performative)]


class SlowTool:
    """A search or a model that takes until ``release`` is set."""

    def __init__(self):
        self.started, self.release = threading.Event(), threading.Event()
        self.released: list[bool] = []

    def wait(self):
        self.started.set()
        self.released.append(self.release.wait(0.5))  # False: the event loop stood still meanwhile


def record_time_limits(monkeypatch) -> dict[GaiaProtocol, float | None]:
    """Fills with the time limit of every ``ask``, by the protocol of its message."""
    limits: dict[GaiaProtocol, float | None] = {}
    original = Actor.ask

    async def ask(self, msg, timeout=DEFAULT_ASK_TIMEOUT, accept=None):
        limits[msg.gaia_protocol] = timeout
        return await original(self, msg, timeout, accept)

    monkeypatch.setattr(Actor, "ask", ask)
    return limits
