"""Supervisor agent (Nadzorca) — role LOKAJ.

A deterministic automaton without a language model (§10.2). It is the only
agent that reads/changes the session state, and the only one that closes the
session — exactly once.

Liveness:
  LOKAJ = StartSesji . ProwadzenieStanuSesji . [ZlecenieUzupełnieniaBazy . WynikUzupełnienia]
          . (KomunikatLuki | WybórTrybu . ProwadzenieStanuSesji . TRYB)
          . ProwadzenieStanuSesji . ZamknięcieSesji
  TRYB  = ZlecenieDiagnozy . (ZgłoszenieOpanowaniaZakresu | ZakończenieSesji)
          | ZlecenieTrybuPytań . ZakończenieSesji
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from agentic_tutor.acl import (
    ACLMessage,
    AgentType,
    GaiaProtocol,
    InteractionProtocol,
    Performative,
    agent_name,
    new_conversation_id,
)
from agentic_tutor.ontology import Mode, Termination


class SessionStateError(RuntimeError):
    """Raised when an operation would violate a LOKAJ safety property."""


class SessionState(BaseModel):
    """Stan sesji — read and changed only by the Supervisor."""

    session_id: str
    subject: str
    is_new: bool
    mode: Mode = Mode.NONE
    termination: Termination = Termination.NONE
    start_conversation: str = ""
    # Agents to notify with ZamknięcieSesji: name → conversation the Supervisor
    # opened with them (answered with cancel) or None (answered with inform).
    active_agents: dict[str, str | None] = Field(default_factory=dict)

    def set_mode(self, mode: Mode) -> None:
        if self.termination is not Termination.NONE:
            raise SessionStateError("Session already closed")
        if self.mode is not Mode.NONE:
            raise SessionStateError(f"Mode already chosen: {self.mode}")
        self.mode = mode

    def close(self, termination: Termination) -> None:
        if termination is Termination.NONE:
            raise SessionStateError("Cannot close with termination 'brak'")
        if self.termination is not Termination.NONE:
            raise SessionStateError("stanSesji.zakończenie ≠ brak ⇒ the value never changes again")
        if termination is Termination.SUCCESS and self.mode is not Mode.TUT:
            raise SessionStateError("stanSesji.zakończenie = sukces ⇒ stanSesji.tryb = TUT")
        if termination is Termination.FAILURE and self.mode is not Mode.NONE:
            raise SessionStateError("Failure only after a failed initial supplement (tryb = brak)")
        self.termination = termination


CLOSING_TEXT = {
    Termination.SUCCESS: "Sesja zakończona sukcesem: wszystkie luki są opanowane albo jawnie oznaczone jako niepokryte.",
    Termination.FAILURE: "Sesja zakończona porażką: nie udało się zbudować bazy wiedzy dla celu nauki.",
    Termination.NEUTRAL: "Sesja zakończona na prośbę studenta.",
}


def parse_mode(choice: str) -> Mode | None:
    """The student's answer to WybórTrybu; None when it is not one of the options."""
    return {"TUT": Mode.TUT, "1": Mode.TUT, "MUT": Mode.MUT, "2": Mode.MUT}.get(choice.strip().upper())


class SupervisorAgent:
    agent_type = AgentType.SUPERVISOR

    def __init__(self, session_id: str):
        self.session_id = session_id
        self.name = agent_name(AgentType.SUPERVISOR, session_id)

    def _msg(self, performative, receiver, gaia, conversation_id, content=None, protocol=None) -> ACLMessage:
        return ACLMessage(
            performative=performative,
            sender=self.name,
            receiver=receiver,
            protocol=protocol or InteractionProtocol.FIPA_REQUEST,
            gaia_protocol=gaia,
            conversation_id=conversation_id,
            content=content or {},
        )

    def order(self, receiver: str, gaia: GaiaProtocol, content: dict, kind: str) -> ACLMessage:
        """ZlecenieUzupełnieniaBazy / ZlecenieDiagnozy / ZlecenieTrybuPytań (request)."""
        return self._msg(
            Performative.REQUEST, receiver, gaia, new_conversation_id(self.session_id, kind), content
        )

    def mode_query(self, student: str, state: SessionState) -> ACLMessage:
        """WybórTrybu (query-ref with the available modes)."""
        return self._msg(
            Performative.QUERY_REF,
            student,
            GaiaProtocol.WYBOR_TRYBU,
            new_conversation_id(self.session_id, "tryb"),
            {"options": {"TUT": "nauka z tutorem", "MUT": "tryb pytań"}, "subject": state.subject},
            protocol=InteractionProtocol.FIPA_QUERY,
        )

    def gap_message(self, student: str, state: SessionState, topic: str) -> ACLMessage:
        """KomunikatLuki — only after a failed initial supplement."""
        return self._msg(
            Performative.INFORM,
            student,
            GaiaProtocol.KOMUNIKAT_LUKI,
            state.start_conversation,
            {"topic": topic, "reason": "Nie znaleziono zweryfikowanych materiałów dla celu nauki."},
            protocol=InteractionProtocol.SINGLE,
        )

    def close_messages(
        self,
        state: SessionState,
        student: str,
        *,
        start: ACLMessage | None = None,
        reason: str | None = None,
    ) -> list[ACLMessage]:
        """ZamknięcieSesji to the student (inform | failure) and to every active agent
        (cancel for conversations the Supervisor opened, inform otherwise).

        With ``start`` (the StartSesji request) the student's message is paired with it
        (``in_reply_to``), as the act that closes the StartSesji conversation.
        ``reason`` tells the student about a technical failure, which also ends neutrally."""
        content = {"termination": state.termination.value, "message": CLOSING_TEXT[state.termination]}
        if reason:
            content |= {"message": f"Sesja przerwana z powodu błędu technicznego ({reason}).", "reason": reason}
        perf = Performative.FAILURE if state.termination is Termination.FAILURE else Performative.INFORM
        closing = self._msg(perf, student, GaiaProtocol.ZAMKNIECIE_SESJI, state.start_conversation, content)
        msgs = [closing.model_copy(update={"in_reply_to": start.reply_with}) if start else closing]
        for agent, conversation in state.active_agents.items():
            msgs.append(
                self._msg(
                    Performative.CANCEL if conversation else Performative.INFORM,
                    agent,
                    GaiaProtocol.ZAMKNIECIE_SESJI,
                    conversation or new_conversation_id(self.session_id, "zamkniecie"),
                    {"termination": state.termination.value},
                )
            )
        return msgs
