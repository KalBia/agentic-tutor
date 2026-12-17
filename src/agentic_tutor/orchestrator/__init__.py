"""Actor runtime: asyncio mailboxes, a message router and a supervision tree.

This package is the message bus promised by design decision 6. Agents become
actors: subclasses of :class:`Actor` that react to
:class:`~agentic_tutor.acl.ACLMessage` objects in handler methods named after
the Gaia protocol. Everything runs on one asyncio event loop with the
standard library only.

Usage::

    from agentic_tutor.acl import ACLMessage, GaiaProtocol, InteractionProtocol, Performative
    from agentic_tutor.orchestrator import Actor, ActorSystem

    class Student(Actor):
        def __init__(self, name, router):
            super().__init__(name, router)
            self.answers = []

        async def on_odpowiedz(self, msg):        # GaiaProtocol.ODPOWIEDZ
            self.answers.append(msg.content)

    class Tutor(Actor):
        async def on_pytanie(self, msg):          # GaiaProtocol.PYTANIE
            reply = msg.reply(Performative.INFORM, {"answer": "42"})
            self.ref(msg.sender).send(reply)      # address the sender by name

    async def main() -> None:
        async with ActorSystem() as system:       # root supervisor; stops everything on exit
            system.spawn("Tutor-s1", Tutor)
            student = system.spawn("AgentStudenta-s1", Student)

            # Ask and await the reply (correlated by reply-with / in-reply-to).
            answer = await student.ask(
                ACLMessage(
                    performative=Performative.QUERY_REF,
                    sender=student.name,
                    receiver="Tutor-s1",
                    protocol=InteractionProtocol.FIPA_QUERY,
                    gaia_protocol=GaiaProtocol.PYTANIE,
                    conversation_id="s1-pytania",
                    content={"question": "What is the residue?"},
                ),
                timeout=5.0,
            )
            assert answer.content == {"answer": "42"}

        # The whole exchange is logged and can be checked afterwards.
        for record in system.message_log:
            print(record.seq, record.message.summary())
        system.message_log.export()               # list of dictionaries

Running an actor without an ``ask`` from the outside is the common case: the
handler of one actor calls ``await self.ask(...)`` and the actor keeps
receiving while it waits, so the reply is never stuck behind the handler.
"""

from __future__ import annotations

from agentic_tutor.orchestrator.actor import (
    DEFAULT_ASK_TIMEOUT,
    Actor,
    ActorFailure,
    ActorStoppedError,
    AskTimeoutError,
    AskUndeliverableError,
    handler_name,
)
from agentic_tutor.orchestrator.mailbox import Mailbox, MailboxClosedError
from agentic_tutor.orchestrator.router import (
    ActorRef,
    DeadLetter,
    DeadLetterReason,
    MessageLog,
    MessageRecord,
    MessageRouter,
)
from agentic_tutor.orchestrator.supervision import (
    DEFAULT_STOP_TIMEOUT,
    ActorSupervisor,
    ActorSystem,
    RestartPolicy,
)

__all__ = [
    "DEFAULT_ASK_TIMEOUT",
    "DEFAULT_STOP_TIMEOUT",
    "Actor",
    "ActorFailure",
    "ActorRef",
    "ActorStoppedError",
    "ActorSupervisor",
    "ActorSystem",
    "AskTimeoutError",
    "AskUndeliverableError",
    "DeadLetter",
    "DeadLetterReason",
    "Mailbox",
    "MailboxClosedError",
    "MessageLog",
    "MessageRecord",
    "MessageRouter",
    "RestartPolicy",
    "handler_name",
]
