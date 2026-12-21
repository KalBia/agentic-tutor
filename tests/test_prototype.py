"""The prototype: the TUT happy path as messages on the actor runtime (Report B, ch. 5 and 11)."""

from __future__ import annotations

import asyncio
import io
from dataclasses import dataclass

import pytest
from orchestrator_support import assert_no_leaked_tasks

from agentic_tutor import llm as llm_module
from agentic_tutor.acl import ACLMessage, AgentType, InteractionProtocol, Performative
from agentic_tutor.acl import GaiaProtocol as G
from agentic_tutor.agents.reviewer import CourseAssessment
from agentic_tutor.ontology import Termination
from agentic_tutor.prototype import EXPECTED_LLM_CALLS, StubLLM, main, no_real_llm, run

STUDENT, SUPERVISOR = AgentType.STUDENT, AgentType.SUPERVISOR
RESEARCHER, REVIEWER = AgentType.RESEARCHER, AgentType.REVIEWER
DIAGNOSTICIAN, TUTOR = AgentType.DIAGNOSTICIAN, AgentType.TUTOR
REQUEST, QUERY, SINGLE = (
    InteractionProtocol.FIPA_REQUEST,
    InteractionProtocol.FIPA_QUERY,
    InteractionProtocol.SINGLE,
)
CRITERIA = [
    "the session closed (ZamknięcieSesji was sent)",
    "the session ended with termination 'sukces'",
    "the knowledge base contains at least one accepted fragment",
    "the message log shows the 13 exchanges in order",
    "every reply is paired with its request",
    "there are no dead letters",
    "the StubLLM was the only LLM",
]


def run_quiet(**kwargs):
    return asyncio.run(run(out=io.StringIO(), quiet=True, **kwargs))


def failed_names(result) -> list[str]:
    return [criterion.name for criterion in result.failed]


# -- the run and its output --------------------------------------------------


def test_main_prints_the_summary_and_exits_zero(capsys):
    assert main(["--quiet"]) == 0

    out = capsys.readouterr().out
    assert "RESULT: SUCCESS" in out
    assert "[FAIL]" not in out
    for name in CRITERIA:
        assert f"[ok] {name}" in out
    assert "termination = sukces" in out


def test_detailed_output_shows_every_message_in_fipa_acl_form(capsys):
    assert main([]) == 0

    out = capsys.readouterr().out
    assert out.count("\n--- #") == 32  # 32 routed messages
    for act in ("(request", "(agree", "(query-ref", "(inform", "(cancel"):
        assert act in out
    for field_name in (":conversation-id", ":reply-with", ":in-reply-to", ":ontology"):
        assert field_name in out
    assert "ZamknięcieSesji (cancel)" in out  # also after the dump: the table
    assert "Researcher -> Reviewer" in out


@pytest.mark.asyncio
async def test_run_meets_every_success_criterion():
    result = await run(out=io.StringIO(), quiet=True)

    assert result.ok, failed_names(result)
    assert result.state is not None
    assert result.state.termination is Termination.SUCCESS
    assert result.state.mode.value == "TUT"
    assert result.fragments == 2  # the course material and the external one
    assert result.llm_calls == EXPECTED_LLM_CALLS
    assert result.foreign_llm == []
    assert result.dead_letters == []
    assert len(result.records) == 32
    await assert_no_leaked_tasks()


# -- the choreography against Report B, chapter 11.1 --------------------------


@dataclass
class Row:
    """One line of the choreography as chapter 11.1 states it.

    ``pair``: an initiating act followed by ``replies`` (same Gaia protocol, other
    direction). ``single``: one act with its own conversation. ``again``: one more
    act of the exchange opened by row ``of``: it reuses that request's conversation
    and, with ``reply``, answers it (in-reply-to = the request's reply-with).
    """

    kind: str
    gaia: G
    sender: AgentType
    receiver: AgentType
    act: Performative
    protocol: InteractionProtocol
    replies: tuple[Performative, ...] = ()
    of: int | None = None
    reply: bool = False

    @property
    def width(self) -> int:
        return 1 + len(self.replies)


def pair(gaia, sender, receiver, act, protocol, *replies):
    return Row("pair", gaia, sender, receiver, act, protocol, replies)


def single(gaia, sender, receiver, protocol=SINGLE):
    return Row("single", gaia, sender, receiver, Performative.INFORM, protocol)


def again(gaia, sender, receiver, act, protocol, of, *, reply=False):
    return Row("again", gaia, sender, receiver, act, protocol, of=of, reply=reply)


CHOREOGRAPHY_11_1: list[Row] = [
    pair(G.START_SESJI, STUDENT, SUPERVISOR, Performative.REQUEST, REQUEST, Performative.AGREE),
    pair(
        G.ZLECENIE_UZUPELNIENIA_BAZY,
        SUPERVISOR,
        RESEARCHER,
        Performative.REQUEST,
        REQUEST,
        Performative.AGREE,
    ),
    pair(G.PROSBA_O_MATERIALY, RESEARCHER, STUDENT, Performative.QUERY_REF, QUERY),
    again(
        G.PRZEKAZANIE_CELU_I_MATERIALOW,
        STUDENT,
        RESEARCHER,
        Performative.INFORM,
        QUERY,
        of=2,
        reply=True,
    ),  # the answer to ProśbaOMateriały has its own name
    pair(
        G.PRZEKAZANIE_MATERIALOW, RESEARCHER, REVIEWER, Performative.REQUEST, REQUEST, Performative.AGREE
    ),  # course material: agree, then the verdict
    again(G.WERDYKT, REVIEWER, RESEARCHER, Performative.INFORM, REQUEST, of=4, reply=True),
    pair(
        G.PRZEKAZANIE_MATERIALOW, RESEARCHER, REVIEWER, Performative.REQUEST, REQUEST, Performative.AGREE
    ),  # external material
    again(G.WERDYKT, REVIEWER, RESEARCHER, Performative.INFORM, REQUEST, of=6, reply=True),
    again(
        G.WYNIK_UZUPELNIENIA, RESEARCHER, SUPERVISOR, Performative.INFORM, REQUEST, of=1, reply=True
    ),
    pair(G.WYBOR_TRYBU, SUPERVISOR, STUDENT, Performative.QUERY_REF, QUERY, Performative.INFORM),
    pair(
        G.ZLECENIE_DIAGNOZY,
        SUPERVISOR,
        DIAGNOSTICIAN,
        Performative.REQUEST,
        REQUEST,
        Performative.AGREE,
    ),
    pair(
        G.WYWIAD_DIAGNOSTYCZNY,
        DIAGNOSTICIAN,
        STUDENT,
        Performative.QUERY_REF,
        QUERY,
        Performative.INFORM,
    ),  # question 1
    pair(
        G.WYWIAD_DIAGNOSTYCZNY,
        DIAGNOSTICIAN,
        STUDENT,
        Performative.QUERY_REF,
        QUERY,
        Performative.INFORM,
    ),  # question 2
    single(G.PRZEKAZANIE_LISTY_LUK, DIAGNOSTICIAN, TUTOR),
    # after PrzekazanieListyLuk the Diagnostyk closes ZlecenieDiagnozy with a final inform
    again(
        G.ZLECENIE_DIAGNOZY,
        DIAGNOSTICIAN,
        SUPERVISOR,
        Performative.INFORM,
        REQUEST,
        of=10,
        reply=True,
    ),
    single(G.KROK_NAUKI, TUTOR, STUDENT),
    pair(
        G.KONTROLA_ZROZUMIENIA, TUTOR, STUDENT, Performative.QUERY_REF, QUERY, Performative.INFORM
    ),
    # not in 11.1: the Tutor's feedback (docs/design.md, decision 2)
    again(G.KONTROLA_ZROZUMIENIA, TUTOR, STUDENT, Performative.INFORM, QUERY, of=16),
    single(G.ZGLOSZENIE_OPANOWANIA_ZAKRESU, TUTOR, SUPERVISOR),
    # ZamknięcieSesji: inform to the student (it closes StartSesji), cancel for the two
    # conversations the Nadzorca opened, inform for the Tutor.
    again(G.ZAMKNIECIE_SESJI, SUPERVISOR, STUDENT, Performative.INFORM, REQUEST, of=0, reply=True),
    again(G.ZAMKNIECIE_SESJI, SUPERVISOR, RESEARCHER, Performative.CANCEL, REQUEST, of=1),
    again(G.ZAMKNIECIE_SESJI, SUPERVISOR, DIAGNOSTICIAN, Performative.CANCEL, REQUEST, of=10),
    single(G.ZAMKNIECIE_SESJI, SUPERVISOR, TUTOR, REQUEST),
]


def type_of(name: str) -> str:
    """The agent type of an instance name: ``Researcher-s1`` -> ``Researcher``."""
    return name.split("-", 1)[0]


@pytest.mark.asyncio
async def test_choreography_exchange_by_exchange_as_in_report_b_11_1():
    result = await run(out=io.StringIO(), quiet=True)
    assert result.ok, failed_names(result)
    messages = result.messages

    position = 0
    requests: dict[int, ACLMessage] = {}
    for index, row in enumerate(CHOREOGRAPHY_11_1):
        acts = messages[position : position + row.width]
        assert len(acts) == row.width, f"row {index} ({row.gaia.value}): message missing"
        position += row.width

        first = acts[0]
        assert first.gaia_protocol is row.gaia, f"row {index}: {first.summary()}"
        assert (type_of(first.sender), type_of(first.receiver)) == (
            row.sender.value,
            row.receiver.value,
        )
        assert (first.performative, first.protocol) == (row.act, row.protocol)

        if row.kind == "pair":
            requests[index] = first
        if row.kind == "again":
            request = requests[row.of]
            assert first.conversation_id == request.conversation_id, (
                f"row {index}: other conversation"
            )
            if row.reply:
                assert first.in_reply_to == request.reply_with, f"row {index}: not paired"
            else:  # a cancel: a new act in the conversation of the order, not a reply
                assert first.in_reply_to is None
        for reply in acts[1:]:  # the reply acts go the other way, in the same conversation
            assert (type_of(reply.sender), type_of(reply.receiver)) == (
                row.receiver.value,
                row.sender.value,
            )
            assert reply.gaia_protocol is row.gaia
            assert reply.performative in row.replies
            assert reply.protocol is row.protocol
            assert reply.conversation_id == first.conversation_id
            assert reply.in_reply_to == first.reply_with

    assert position == len(messages), "the log has messages beyond the choreography"


# -- a corrupted flow is detected ---------------------------------------------


def test_rejected_material_ends_in_a_reported_failure(capsys):
    result = run_quiet(stub=StubLLM(accept_materials=False))

    assert not result.ok
    assert result.state is not None and result.state.termination is Termination.FAILURE
    assert result.fragments == 0
    assert failed_names(result) == [
        "the session ended with termination 'sukces'",
        "the knowledge base contains at least one accepted fragment",
        "the message log shows the 13 exchanges in order",
        "the StubLLM was the only LLM",
    ]
    assert result.messages[12].performative is Performative.FAILURE  # WynikUzupełnienia

    assert main(["--quiet"], stub=StubLLM(accept_materials=False)) == 1
    out = capsys.readouterr().out
    assert "RESULT: FAILURE" in out
    assert "[FAIL] the session ended with termination 'sukces'" in out


def test_a_real_llm_client_in_the_run_fails_the_run():
    class Sneaky(StubLLM):
        """Answers like the stub but also builds a real client once."""

        def ask_structured(self, system, user, schema):
            if schema is CourseAssessment:
                try:
                    llm_module.ChatLLM(None)
                except RuntimeError:
                    pass  # the tripwire refuses; the run must still report it
            return super().ask_structured(system, user, schema)

    result = run_quiet(stub=Sneaky())

    assert failed_names(result) == ["the StubLLM was the only LLM"]
    assert result.foreign_llm == ["ChatLLM.__init__()"]


def test_no_real_llm_refuses_and_restores_the_client():
    original = llm_module.ChatLLM.__init__
    with no_real_llm() as foreign:
        with pytest.raises(RuntimeError, match="no real LLM"):
            llm_module.ChatLLM(None)  # make_llm() does exactly this
        with pytest.raises(RuntimeError, match="no real LLM"):
            llm_module.ChatLLM.ask(None, "system", "user")
        assert foreign == ["ChatLLM.__init__()", "ChatLLM.ask()"]
    assert llm_module.ChatLLM.__init__ is original
    assert llm_module.ChatLLM.ask.__name__ == "ask"
