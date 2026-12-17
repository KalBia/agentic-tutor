"""Shared helpers of the orchestrator tests (message builder, leak check, polling)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable

from agentic_tutor.acl import ACLMessage, GaiaProtocol, InteractionProtocol, Performative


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


async def assert_no_leaked_tasks() -> None:
    """Fail if any asyncio task other than the calling one is still alive."""
    await asyncio.sleep(0)  # let cancelled tasks finish
    others = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
    assert others == [], f"tasks left running: {others}"
