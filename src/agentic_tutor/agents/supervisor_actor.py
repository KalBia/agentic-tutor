"""Nadzorca as an actor: the LOKAJ role over messages (Report B, 10.1.3 and 11.1).

A deterministic automaton. It never waits inside a handler: orders and queries are sent, and
their answers are ordinary messages, so ZakończenieSesji works in every phase.

It is the single point of failure of a session (9.1), so everything it knows is one
:class:`Snapshot`, saved at every step, and a restarted actor goes on from there:

* A message is saved before it is handled, because the runtime does not deliver it again
  after a crash. The write that stores its effects also removes it, so it never counts twice.
* The effects, among them the messages to send, are saved before anything is sent. A crash
  before the next write sends them again with the same ``reply_with``; the receivers ignore
  repeated orders.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from pydantic import BaseModel, Field

from agentic_tutor.acl import ACLMessage, GaiaProtocol, Performative
from agentic_tutor.agents.supervisor import SessionState, SupervisorAgent, parse_mode
from agentic_tutor.ontology import Mode, Termination
from agentic_tutor.orchestrator import Actor, MessageRouter
from agentic_tutor.storage.sessions import SessionStore

logger = logging.getLogger(__name__)


class Snapshot(BaseModel):
    state: SessionState | None = None  # None before StartSesji
    start: ACLMessage | None = None
    awaiting: ACLMessage | None = None  # the order or query without its last answer
    outbox: list[ACLMessage] = Field(default_factory=list)
    handling: ACLMessage | None = None
    repeated: bool = False  # ``handling`` crashed the actor once already


def _technical_error(result: ACLMessage) -> str | None:
    """The error of a supplement in which nothing could be verified (docs/design.md, decision 11)."""
    return None if result.content.get("verdicts") else result.content.get("error")


class SupervisorActor(Actor):
    def __init__(
        self,
        name: str,
        router: MessageRouter,
        agent: SupervisorAgent,
        *,
        subject: str,
        student: str,
        researcher: str,
        diagnostician: str,
        tutor: str,
        store: SessionStore,
        on_closed: Callable[[SessionState], None] = lambda state: None,
    ) -> None:
        """``on_closed`` is called once when ZamknięcieSesji has been sent; after a restart it
        may be called again."""
        super().__init__(name, router)
        self.agent = agent
        self.subject = subject
        self.student = student
        self.researcher = researcher
        self.diagnostician = diagnostician
        self.tutor = tutor
        self.store = store
        self.on_closed = on_closed
        self.now = Snapshot()
        self._reported = False  # of this instance, so not in the snapshot

    # -- one step ----------------------------------------------------------

    async def startup(self) -> None:
        saved = self.store.load(self.agent.session_id)
        if saved is None:
            return
        self.now = Snapshot.model_validate_json(saved)
        logger.warning("%s goes on from its saved state", self.name)
        if self.now.handling is None:
            self._send_all()
        elif not self.now.repeated:
            self.now.repeated = True
            self._handle(self.now.handling)
        else:
            self._give_up(self.now.handling)

    async def handle(self, msg: ACLMessage) -> None:
        self._handle(msg)

    def _handle(self, msg: ACLMessage) -> None:
        self.now.handling = msg
        self._save()
        self._react(msg)
        self._finish_step()

    def _give_up(self, msg: ACLMessage) -> None:
        """The message crashed the actor twice, and without it the session cannot go on."""
        if self.now.state is None:
            self._open(msg)
        if self.state.termination is Termination.NONE:
            self._close(Termination.NEUTRAL, reason=f"nie udało się obsłużyć {msg.gaia_protocol.value}")
        self._finish_step()

    def _finish_step(self) -> None:
        self.now.handling, self.now.repeated = None, False
        self._save()
        self._send_all()

    def _send_all(self) -> None:
        while self.now.outbox:
            undelivered = [msg for msg in self.now.outbox if not self.tell(msg.receiver, msg)]
            self.now.outbox = []
            if self.now.awaiting in undelivered:
                self._not_done(self.now.awaiting, "adresat jest niedostępny", "adresat jest niedostępny")
            self._save()
        if self.now.state is not None and self.now.state.termination is not Termination.NONE:
            self._report_closed(self.now.state)

    def _report_closed(self, state: SessionState) -> None:
        if self._reported:
            return
        self._reported = True
        try:
            self.on_closed(state)
        except Exception:  # not our error, and a crash here would repeat after every restart
            logger.exception("%s: on_closed failed", self.name)

    def _save(self) -> None:
        self.store.save(self.agent.session_id, self.now.model_dump_json())

    # -- transitions -------------------------------------------------------

    @property
    def state(self) -> SessionState:
        assert self.now.state is not None
        return self.now.state

    def _react(self, msg: ACLMessage) -> None:
        order = self.now.awaiting
        if msg.gaia_protocol is GaiaProtocol.START_SESJI:
            self._on_start(msg)
        elif self.now.state is None or self.state.termination is not Termination.NONE:
            self._ignore(msg)
        elif msg.gaia_protocol is GaiaProtocol.ZAKONCZENIE_SESJI and msg.sender == self.student:
            self._close(Termination.NEUTRAL)
        elif msg.gaia_protocol is GaiaProtocol.ZGLOSZENIE_OPANOWANIA_ZAKRESU and self.state.mode is Mode.TUT:
            if msg.performative is Performative.INFORM:
                self._close(Termination.SUCCESS)
            else:
                self._close(Termination.NEUTRAL, reason="Tutor nie może kontynuować nauki")
        elif order is not None and msg.in_reply_to == order.reply_with:
            self._on_answer(order, msg)
        else:
            self._ignore(msg)

    def _on_start(self, msg: ACLMessage) -> None:
        if self.now.start is not None:
            if msg.reply_with != self.now.start.reply_with:
                self.now.outbox.append(msg.reply(Performative.REFUSE, {"reason": "sesja już istnieje"}))
            return
        self._open(msg)
        self.now.outbox.append(msg.reply(Performative.AGREE))
        if self.state.is_new:
            # The order carries no goal (R2): the student gives it to the Researcher.
            content = {"subject": self.subject, "new_session": True}
            self._order(self.researcher, GaiaProtocol.ZLECENIE_UZUPELNIENIA_BAZY, content, "zlecenie")
        else:
            self._ask_mode()

    def _open(self, start: ACLMessage) -> None:
        self.now.start = start
        self.now.state = SessionState(
            session_id=self.agent.session_id,
            subject=self.subject,
            is_new=bool(start.content.get("new_session", True)),
            start_conversation=start.conversation_id,
            active_agents={self.researcher: None},
        )

    def _on_answer(self, order: ACLMessage, msg: ACLMessage) -> None:
        if msg.performative is Performative.AGREE:
            return
        if msg.performative is not Performative.INFORM:
            self._not_done(order, "zlecenie nie zostało wykonane", _technical_error(msg))
        elif order.gaia_protocol is GaiaProtocol.ZLECENIE_UZUPELNIENIA_BAZY:
            self._ask_mode()
        elif order.gaia_protocol is GaiaProtocol.WYBOR_TRYBU:
            self._on_mode(msg)
        else:  # the Diagnostyk is done; the next message comes from the Tutor
            self.now.awaiting = None

    def _ask_mode(self) -> None:
        self._await(self.agent.mode_query(self.student, self.state))

    def _on_mode(self, msg: ACLMessage) -> None:
        mode = parse_mode(str(msg.content.get("mode", "")))
        if mode is None:
            self._ask_mode()
            return
        self.state.set_mode(mode)
        content = {"subject": self.subject}
        if mode is Mode.TUT:
            self._order(self.diagnostician, GaiaProtocol.ZLECENIE_DIAGNOZY, content, "diag")
            # Activated by the Diagnostyk, but told about the end by the Nadzorca, who cannot
            # know whether PrzekazanieListyLuk is already on its way.
            self.state.active_agents[self.tutor] = None
        else:
            self._order(self.tutor, GaiaProtocol.ZLECENIE_TRYBU_PYTAN, content, "mut")

    def _not_done(self, order: ACLMessage, reason: str, error: str | None = None) -> None:
        """An order or a query was refused, failed or did not arrive; ``error``: for a technical
        reason."""
        if order.gaia_protocol is GaiaProtocol.ZLECENIE_UZUPELNIENIA_BAZY:  # rule 12
            if error is None:
                self.now.outbox.append(self.agent.gap_message(self.student, self.state, self.subject))
            # Otherwise nobody knows whether there are materials, so no KomunikatLuki.
            self._close(Termination.FAILURE, reason=error)
        else:
            self._close(Termination.NEUTRAL, reason=f"{order.gaia_protocol.value}: {reason}")

    def _order(self, receiver: str, gaia: GaiaProtocol, content: dict, kind: str) -> None:
        order = self.agent.order(receiver, gaia, content, kind)
        self.state.active_agents[receiver] = order.conversation_id
        self._await(order)

    def _await(self, msg: ACLMessage) -> None:
        self.now.awaiting = msg
        self.now.outbox.append(msg)

    def _close(self, termination: Termination, *, reason: str | None = None) -> None:
        """The single closing sequence (rule 28)."""
        self.state.close(termination)  # raises when the session is closed already
        self.now.outbox += self.agent.close_messages(
            self.state, self.student, start=self.now.start, reason=reason
        )

    def _ignore(self, msg: ACLMessage) -> None:
        logger.info("%s ignores a message that fits no step of the session: %s", self.name, msg.summary())
