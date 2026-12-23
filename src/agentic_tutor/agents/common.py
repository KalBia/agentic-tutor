"""Helpers shared by agents that may hit a gap in BWB (Diagnostyk, Tutor)."""

from __future__ import annotations

from agentic_tutor.acl import (
    ACLMessage,
    GaiaProtocol,
    InteractionProtocol,
    Performative,
    new_conversation_id,
)
from agentic_tutor.agents.researcher import CycleOutcome, ResearcherAgent
from agentic_tutor.ontology import Fragment, SupplementRequest


def request_supplement(
    requester: str,
    researcher: ResearcherAgent,
    request: SupplementRequest,
    session_id: str,
) -> tuple[ACLMessage, CycleOutcome]:
    """ŻądanieUzupełnienia (FIPA-Request) → WynikUzupełnienia.

    The requester waits for the result (cycles are sequential within a
    session), which is why one Researcher per session suffices (§8).
    """
    msg = supplement_message(requester, researcher.name, request, session_id)
    return msg, researcher.handle_request(msg)


def supplement_message(
    requester: str, researcher: str, request: SupplementRequest, session_id: str
) -> ACLMessage:
    """ŻądanieUzupełnienia."""
    return ACLMessage(
        performative=Performative.REQUEST,
        sender=requester,
        receiver=researcher,
        protocol=InteractionProtocol.FIPA_REQUEST,
        gaia_protocol=GaiaProtocol.ZADANIE_UZUPELNIENIA,
        conversation_id=new_conversation_id(session_id, "uzup"),
        content=request.model_dump(mode="json"),
    )


def format_fragments(fragments: list[Fragment]) -> str:
    return "\n---\n".join(f"{f.citation()}\n{f.content}" for f in fragments)
