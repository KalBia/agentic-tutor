"""FIPA-ACL message envelope (Report B, section 11).

All 19 Gaia protocols are mapped onto two standard FIPA interaction protocols
(FIPA-Request, FIPA-Query) plus single ``inform`` / ``cancel`` acts. Agents in
this code base exchange :class:`ACLMessage` objects; the session graph appends
every message to a transcript so a run can be checked against the
collaboration diagram (Appendix A, Table 3).
"""

from __future__ import annotations

import json
import uuid
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class Performative(StrEnum):
    REQUEST = "request"
    QUERY_REF = "query-ref"
    AGREE = "agree"
    REFUSE = "refuse"
    INFORM = "inform"
    FAILURE = "failure"
    CANCEL = "cancel"


class InteractionProtocol(StrEnum):
    FIPA_REQUEST = "fipa-request"
    FIPA_QUERY = "fipa-query"
    SINGLE = "single-act"  # one-shot inform without a surrounding protocol


class AgentType(StrEnum):
    """Agent types from the agent model (section 8)."""

    STUDENT = "AgentStudenta"  # role STUDENT
    SUPERVISOR = "Nadzorca"  # role LOKAJ
    RESEARCHER = "Researcher"  # role BADACZ
    REVIEWER = "Reviewer"  # role RECENZENT (one instance per subject)
    DIAGNOSTICIAN = "Diagnostyk"  # role DIAGNOSTYK
    TUTOR = "Tutor"  # roles NAUCZYCIEL + MENTOR


class GaiaProtocol(StrEnum):
    """The 19 exchanges of the interaction model (section 5) after revision."""

    START_SESJI = "StartSesji"
    ZLECENIE_UZUPELNIENIA_BAZY = "ZlecenieUzupełnieniaBazy"
    PROSBA_O_MATERIALY = "ProśbaOMateriały"
    PRZEKAZANIE_CELU_I_MATERIALOW = "PrzekazanieCeluiMateriałów"
    PRZEKAZANIE_MATERIALOW = "PrzekazanieMateriałów"
    WERDYKT = "Werdykt"
    ZADANIE_UZUPELNIENIA = "ŻądanieUzupełnienia"
    WYNIK_UZUPELNIENIA = "WynikUzupełnienia"
    KOMUNIKAT_LUKI = "KomunikatLuki"
    WYBOR_TRYBU = "WybórTrybu"
    ZLECENIE_DIAGNOZY = "ZlecenieDiagnozy"
    WYWIAD_DIAGNOSTYCZNY = "WywiadDiagnostyczny"
    PRZEKAZANIE_LISTY_LUK = "PrzekazanieListyLuk"
    KROK_NAUKI = "KrokNauki"
    KONTROLA_ZROZUMIENIA = "KontrolaZrozumienia"
    PYTANIE = "Pytanie"
    ODPOWIEDZ = "Odpowiedź"
    ZGLOSZENIE_OPANOWANIA_ZAKRESU = "ZgłoszenieOpanowaniaZakresu"
    ZGLOSZENIE_NIESPOJNOSCI = "ZgłoszenieNiespójności"
    WYNIK_PONOWNEJ_WERYFIKACJI = "WynikPonownejWeryfikacji"
    ZAKONCZENIE_SESJI = "ZakończenieSesji"
    ZLECENIE_TRYBU_PYTAN = "ZlecenieTrybuPytań"
    ZAMKNIECIE_SESJI = "ZamknięcieSesji"


ONTOLOGY = "bwb-nauka-v1"


def new_conversation_id(session_id: str, kind: str) -> str:
    return f"{session_id}-{kind}-{uuid.uuid4().hex[:6]}"


class ACLMessage(BaseModel):
    performative: Performative
    sender: str
    receiver: str
    protocol: InteractionProtocol
    gaia_protocol: GaiaProtocol
    conversation_id: str
    reply_with: str | None = Field(default_factory=lambda: f"msg-{uuid.uuid4().hex[:8]}")
    in_reply_to: str | None = None
    language: str = "json"
    ontology: str = ONTOLOGY
    content: dict[str, Any] = Field(default_factory=dict)

    def reply(
        self,
        performative: Performative,
        content: dict[str, Any] | None = None,
        *,
        gaia_protocol: GaiaProtocol | None = None,
    ) -> ACLMessage:
        """Build a reply in the same conversation (swaps sender/receiver)."""
        return ACLMessage(
            performative=performative,
            sender=self.receiver,
            receiver=self.sender,
            protocol=self.protocol,
            gaia_protocol=gaia_protocol or self.gaia_protocol,
            conversation_id=self.conversation_id,
            in_reply_to=self.reply_with,
            content=content or {},
        )

    def render(self) -> str:
        """FIPA-ACL string form, as in the example of section 11.2."""
        content = json.dumps(self.content, ensure_ascii=False)
        lines = [
            f"({self.performative.value}",
            f"  :sender          (agent-identifier :name {self.sender})",
            f"  :receiver        (set (agent-identifier :name {self.receiver}))",
            f"  :protocol        {self.protocol.value}",
            f"  :conversation-id \"{self.conversation_id}\"",
        ]
        if self.reply_with:
            lines.append(f"  :reply-with      \"{self.reply_with}\"")
        if self.in_reply_to:
            lines.append(f"  :in-reply-to     \"{self.in_reply_to}\"")
        lines += [
            f"  :language        {self.language}",
            f"  :ontology        {self.ontology}",
            f"  :content         {json.dumps(content, ensure_ascii=False)})",
        ]
        return "\n".join(lines)

    def summary(self) -> str:
        return (
            f"{self.sender} → {self.receiver}: {self.gaia_protocol.value} "
            f"({self.performative.value})"
        )


def agent_name(agent: AgentType, scope: str) -> str:
    """Instance name, e.g. ``Tutor-s14`` (session scope) or ``Reviewer-<subject>``."""
    return f"{agent.value}-{scope}"
