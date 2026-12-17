"""The Week 1 prototype: one whole TUT session as messages between actors.

What it proves
    Every exchange of the happy path of Report B (ch. 5 "Model interakcji", ch. 11.1)
    is an :class:`~agentic_tutor.acl.ACLMessage` routed by the actor runtime's
    ``MessageRouter``: the six agent types are actors with a mailbox, and no agent
    calls another agent's method to get something done. One session, in this order::

        1  StartSesji                   AgentStudenta -> Nadzorca    request / agree
        2  ZlecenieUzupełnieniaBazy     Nadzorca -> Researcher      request / agree
        3  ProśbaOMateriały /           Researcher -> AgentStudenta query-ref / inform
           PrzekazanieCeluiMateriałów
        4  PrzekazanieMateriały /       Researcher -> Reviewer      request / agree, inform
           Werdykt                                                     (once per material)
        5  WynikUzupełnienia            Researcher -> Nadzorca      inform
        6  WybórTrybu                   Nadzorca -> AgentStudenta    query-ref / inform
        7  ZlecenieDiagnozy             Nadzorca -> Diagnostyk       request / agree, inform
        8  WywiadDiagnostyczny          Diagnostyk -> AgentStudenta query-ref / inform
                                                                     (once per question)
        9  PrzekazanieListyLuk          Diagnostyk -> Tutor          inform
       10  KrokNauki                    Tutor -> AgentStudenta       inform
       11  KontrolaZrozumienia          Tutor -> AgentStudenta       query-ref / inform
       12  ZgłoszenieOpanowaniaZakresu  Tutor -> Nadzorca            inform
       13  ZamknięcieSesji              Nadzorca -> everyone         inform / failure (student),
                                                                     cancel / inform (agents)

What is real and what is stubbed
    Real: the actor runtime (:mod:`agentic_tutor.orchestrator`), the FIPA-ACL
    envelope, the business logic of the agents (:mod:`agentic_tutor.agents`), the
    in-memory SQLite knowledge base, ``load_course_materials`` and the static search
    catalog. Stubbed: the LLM (:class:`StubLLM` — deterministic, and the only client
    of the run) and the student (:class:`StudentActor`, scripted). No database server,
    no UI.

The actors (``<session>`` is the session id, ``<subject>`` the subject)::

    root supervisor
    ├── AgentStudenta-<session>   StudentActor      scripted student (STUDENT)
    ├── Nadzorca-<session>        SupervisorActor   LOKAJ, owns SessionState
    └── "agents" supervisor
        ├── Researcher-<session>  ResearcherActor   BADACZ
        ├── Reviewer-<subject>    ReviewerActor     RECENZENT
        ├── Diagnostyk-<session>  DiagnosticianActor
        └── Tutor-<session>       TutorActor        NAUCZYCIEL

How to run it
    From the repository root::

        uv run python -m prototype           # every message in FIPA-ACL string form, then the table
        uv run python -m prototype --quiet   # the table, the final state and the checks only

    The exit code is 0 only when every success criterion holds (see
    :func:`check_run`), otherwise 1. From Python, ``await run()`` prints the same and returns a
    :class:`PrototypeRun` with the message log, the checks and the final state.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from pydantic import BaseModel

from agentic_tutor import llm as llm_module
from agentic_tutor.acl import (
    ACLMessage,
    AgentType,
    GaiaProtocol,
    InteractionProtocol,
    Performative,
    agent_name,
    new_conversation_id,
)
from agentic_tutor.agents.diagnostician import (
    AnswerAnalysis,
    DiagnosticianAgent,
    GapItem,
    GapList,
    InterviewPlan,
)
from agentic_tutor.agents.researcher import ResearcherAgent
from agentic_tutor.agents.reviewer import (
    CourseAssessment,
    ReviewAssessment,
    ReviewerAgent,
    verdict_from_reply,
)
from agentic_tutor.agents.supervisor import SessionState, SupervisorAgent
from agentic_tutor.agents.tutor import DecisionDraft, StepDraft, TutorAgent
from agentic_tutor.config import Settings
from agentic_tutor.ontology import (
    Fragment,
    Gap,
    GapState,
    InterviewItem,
    LearningStep,
    Material,
    Mode,
    StepDecision,
    SupplementRequest,
    SupplementResult,
    Termination,
    VerdictKind,
)
from agentic_tutor.orchestrator import DeadLetter, MessageRecord, MessageRouter
from agentic_tutor.orchestrator.actor import Actor
from agentic_tutor.orchestrator.supervision import ActorSystem
from agentic_tutor.storage.knowledge_base import KnowledgeBase
from agentic_tutor.tools.documents import load_course_materials
from agentic_tutor.tools.search import MaterialSearch, StaticCatalogSearch

SUBJECT = "Analiza zespolona"
SESSION_ID = "s1"
LECTURE = Path(__file__).resolve().parents[2] / "examples" / "materials" / "wyklad_residua.md"
GOAL = "twierdzenie o residuach"
G = GaiaProtocol  # shorthand, for the table of the happy path


# ---------------------------------------------------------------------------
# The stubbed LLM
# ---------------------------------------------------------------------------

EXPECTED_LLM_CALLS = [
    "CourseAssessment",  # the course material: related to the goal and readable
    "ReviewAssessment",  # the external material: accepted at the first verdict
    "InterviewPlan",  # two diagnostic questions
    "AnswerAnalysis",
    "AnswerAnalysis",
    "GapList",  # one gap, covered by the accepted fragments
    "StepDraft",  # KrokNauki
    "DecisionDraft",  # KontrolaZrozumienia -> "opanowana"
]
"""Structured outputs the happy path asks for, in order."""


@dataclass(frozen=True)
class LLMCall:
    schema: str
    system: str
    user: str


class StubLLM:
    """Deterministic stand-in for the LLM (implements the ``LLM`` protocol).

    The answers are fixed by the scenario, not by the prompt: the course material is
    related to the goal and readable, the external material is accepted at the first
    verdict (``accept_materials=False`` rejects everything, for a failing run), the
    interview has two questions, the gap list has one gap ("twierdzenie o residuach",
    which the accepted fragments cover) and the control answer is judged "opanowana".
    Every call is recorded in :attr:`calls`.
    """

    def __init__(
        self,
        *,
        accept_materials: bool = True,
        questions: tuple[str, ...] = (
            "Czym jest residuum funkcji w punkcie z_0?",
            "Jak oblicza się całkę po konturze zamkniętym?",
        ),
        gap_topic: str = GOAL,
        decision: str = "opanowana",
    ) -> None:
        self.calls: list[LLMCall] = []
        self._answers: dict[str, Callable[[], BaseModel]] = {
            "CourseAssessment": lambda: CourseAssessment(
                related_to_goal=accept_materials, readable=True, topics=["residua"], difficulty=2
            ),
            "ReviewAssessment": lambda: ReviewAssessment(
                verdict="zaakceptowany" if accept_materials else "odrzucony",
                justification="Treść jest poprawna i zgodna z celem nauki."
                if accept_materials
                else "Treść nie dotyczy celu nauki.",
                topics=["residua", "twierdzenie o residuach"],
                difficulty=3,
            ),
            "InterviewPlan": lambda: InterviewPlan(questions=list(questions)),
            "AnswerAnalysis": lambda: AnswerAnalysis(analysis="Odpowiedź poprawna, bez uzasadnienia."),
            "GapList": lambda: GapList(gaps=[GapItem(topic=gap_topic)]),
            "StepDraft": lambda: StepDraft(
                content="Residuum funkcji w punkcie z_0 to współczynnik a_{-1} rozwinięcia "
                "w szereg Laurenta wokół z_0.",
                control_question="Czym jest residuum funkcji w punkcie z_0?",
            ),
            "DecisionDraft": lambda: DecisionDraft(decision=decision, feedback="Odpowiedź poprawna."),
        }

    def ask(self, system: str, user: str) -> str:
        raise RuntimeError("the prototype uses structured output only: ask() is not scripted")

    def ask_structured(self, system: str, user: str, schema: type[BaseModel]) -> BaseModel:
        self.calls.append(LLMCall(schema.__name__, system, user))
        if schema.__name__ not in self._answers:
            raise RuntimeError(f"StubLLM has no scripted answer for {schema.__name__}")
        return self._answers[schema.__name__]()

    @property
    def schemas(self) -> list[str]:
        """Names of the structured-output schemas asked for, in order."""
        return [call.schema for call in self.calls]


@contextlib.contextmanager
def no_real_llm() -> Iterator[list[str]]:
    """Put tripwires on the real LLM client while the prototype runs.

    ``ChatLLM`` is the only real implementation of the ``LLM`` protocol, so its
    constructor and both methods (and ``make_llm``, which builds it) are replaced by
    functions that record the attempt and raise. What is recorded is a violation of
    "the stub is the only LLM". The originals are restored on exit.
    """
    foreign: list[str] = []

    def tripwire(owner: object, name: str) -> Callable[..., Any]:
        def refuse(*args: object, **kwargs: object) -> Any:
            foreign.append(f"{owner_name}.{name}()")
            raise RuntimeError(f"the prototype has no real LLM: {owner_name}.{name}() was called")

        owner_name = getattr(owner, "__name__", str(owner))
        return refuse

    targets = [(llm_module.ChatLLM, name) for name in ("__init__", "ask", "ask_structured")]
    targets.append((llm_module, "make_llm"))
    saved = [(owner, name, getattr(owner, name)) for owner, name in targets]
    try:
        for owner, name in targets:
            setattr(owner, name, tripwire(owner, name))
        yield foreign
    finally:
        for owner, name, original in saved:
            setattr(owner, name, original)


# ---------------------------------------------------------------------------
# The scripted student
# ---------------------------------------------------------------------------


@dataclass
class StudentScript:
    """What the scripted student answers, in the order it is asked."""

    goal: str = GOAL
    materials: list[dict[str, Any]] = field(default_factory=list)
    mode: str = "TUT"
    interview_answers: tuple[str, ...] = (
        "To współczynnik a_{-1} rozwinięcia w szereg Laurenta.",
        "2πi razy suma residuów wewnątrz konturu.",
    )
    control_answer: str = "To współczynnik a_{-1} rozwinięcia w szereg Laurenta wokół z_0."


@dataclass(frozen=True)
class Cast:
    """The agents of one session and their instance names (agent model, section 8)."""

    session_id: str
    subject: str

    @property
    def student(self) -> str:
        return agent_name(AgentType.STUDENT, self.session_id)

    @property
    def supervisor(self) -> str:
        return agent_name(AgentType.SUPERVISOR, self.session_id)

    @property
    def researcher(self) -> str:
        return agent_name(AgentType.RESEARCHER, self.session_id)

    @property
    def reviewer(self) -> str:
        return agent_name(AgentType.REVIEWER, self.subject.replace(" ", "_"))

    @property
    def diagnostician(self) -> str:
        return agent_name(AgentType.DIAGNOSTICIAN, self.session_id)

    @property
    def tutor(self) -> str:
        return agent_name(AgentType.TUTOR, self.session_id)

    @property
    def names(self) -> list[str]:
        return [
            self.student,
            self.supervisor,
            self.researcher,
            self.reviewer,
            self.diagnostician,
            self.tutor,
        ]


class BestCatalogHit:
    """The Researcher's search tool in the prototype: the single best catalog hit,
    so that one external material is verified (the session stays readable)."""

    def __init__(self, catalog: MaterialSearch):
        self._catalog = catalog

    def search(self, subject: str, query: str, *, limit: int = 5) -> list[Material]:
        return self._catalog.search(subject, query, limit=1)


# ---------------------------------------------------------------------------
# The actors
# ---------------------------------------------------------------------------


class SessionActor(Actor):
    """Base class of the prototype's actors: an ``ask`` that also checks the exchange.

    ``Actor.ask`` pairs a reply by ``in_reply_to`` alone; here the caller also names
    the Gaia exchange the reply must carry. The ask waits for that reply act only:
    the ``agree`` that opens a FIPA-Request conversation keeps the exchange of the
    request and is left to the ordinary handlers. A wrong final answer is reported
    by the check below, not used.
    """

    async def ask_exchange(self, msg: ACLMessage, expected: GaiaProtocol) -> ACLMessage:
        reply = await self.ask(msg, accept=lambda answer: answer.gaia_protocol is expected)
        if reply.gaia_protocol is not expected:
            raise RuntimeError(
                f"{self.name}: expected {expected.value} in reply to {msg.summary()}, "
                f"got {reply.summary()}"
            )
        return reply


class StudentActor(SessionActor):
    """AgentStudenta as a scripted driver: opens the session and answers what it is asked."""

    def __init__(self, name: str, router: MessageRouter, cast: Cast, script: StudentScript) -> None:
        super().__init__(name, router)
        self.cast = cast
        self.script = script
        self.interview_answers = list(script.interview_answers)
        self.agreement: ACLMessage | None = None
        self.steps: list[dict[str, Any]] = []
        self.closing: ACLMessage | None = None
        self.gap_message: ACLMessage | None = None

    async def startup(self) -> None:
        # StartSesji (request). The conversation stays open for the whole session and
        # is closed by ZamknięcieSesji (11.1).
        self.tell(
            self.cast.supervisor,
            ACLMessage(
                performative=Performative.REQUEST,
                sender=self.name,
                receiver=self.cast.supervisor,
                protocol=InteractionProtocol.FIPA_REQUEST,
                gaia_protocol=G.START_SESJI,
                conversation_id=new_conversation_id(self.cast.session_id, "sesja"),
                content={"new_session": True},
            ),
        )

    def _answer(self, msg: ACLMessage, content: dict[str, Any], gaia: GaiaProtocol) -> None:
        self.tell(msg.sender, msg.reply(Performative.INFORM, content, gaia_protocol=gaia))

    async def on_start_sesji(self, msg: ACLMessage) -> None:  # the Nadzorca's agree
        self.agreement = msg

    # Spelled as the runtime derives it from "ProśbaOMateriały" (diacritics dropped, no
    # split between two capital letters): handler_name(GaiaProtocol.PROSBA_O_MATERIALY).
    async def on_prosba_o_materialy(self, msg: ACLMessage) -> None:
        # PrzekazanieCeluiMateriałów: the goal and the unverified course materials (R2).
        self._answer(
            msg,
            {"goal": self.script.goal, "materials": self.script.materials},
            G.PRZEKAZANIE_CELU_I_MATERIALOW,
        )

    async def on_wybor_trybu(self, msg: ACLMessage) -> None:
        self._answer(msg, {"mode": self.script.mode}, G.WYBOR_TRYBU)

    async def on_wywiad_diagnostyczny(self, msg: ACLMessage) -> None:
        answer = self.interview_answers.pop(0) if self.interview_answers else "nie wiem"
        self._answer(msg, {"answer": answer}, G.WYWIAD_DIAGNOSTYCZNY)

    async def on_krok_nauki(self, msg: ACLMessage) -> None:
        self.steps.append(msg.content)

    async def on_kontrola_zrozumienia(self, msg: ACLMessage) -> None:
        self._answer(msg, {"answer": self.script.control_answer}, G.KONTROLA_ZROZUMIENIA)

    async def on_zamkniecie_sesji(self, msg: ACLMessage) -> None:
        self.closing = msg

    async def on_komunikat_luki(self, msg: ACLMessage) -> None:
        self.gap_message = msg


class SupervisorActor(SessionActor):
    """Nadzorca (LOKAJ): a deterministic automaton that owns the session state.

    One step per message, and no step waits for an order's result inside a handler:
    a FIPA-Request conversation has two reply acts (``agree``, then the result) and
    ``Actor.ask`` returns on the first one, so orders are sent with ``tell`` and their
    result is taken in a handler (:meth:`on_wynik_uzupelnienia`,
    :meth:`on_zlecenie_diagnozy`). Queries, which have one reply act, use
    :meth:`ask_exchange`.
    """

    def __init__(
        self,
        name: str,
        router: MessageRouter,
        agent: SupervisorAgent,
        cast: Cast,
        finished: asyncio.Future[SessionState],
    ) -> None:
        super().__init__(name, router)
        self.agent = agent
        self.cast = cast
        self.finished = finished  # resolved with the final state when the session closes
        self.state: SessionState | None = None
        self.start: ACLMessage | None = None
        self.awaiting: ACLMessage | None = None  # the order whose reply acts are outstanding

    @property
    def session(self) -> SessionState:
        if self.state is None:
            raise RuntimeError("Nadzorca: there is no session; StartSesji did not arrive")
        return self.state

    def _send(self, msg: ACLMessage) -> None:
        self.tell(msg.receiver, msg)

    def _reply_act(self, msg: ACLMessage, *acts: Performative, final: bool) -> None:
        """Check that ``msg`` is one of ``acts`` answering the outstanding order."""
        order = self.awaiting
        if (
            order is None
            or msg.performative not in acts
            or msg.conversation_id != order.conversation_id
            or msg.in_reply_to != order.reply_with
        ):
            raise RuntimeError(f"Nadzorca: {msg.summary()} does not answer the outstanding order")
        if final:
            self.awaiting = None

    async def on_start_sesji(self, msg: ACLMessage) -> None:
        if self.state is not None:
            raise RuntimeError("Nadzorca: StartSesji arrived for a session that already exists")
        self.start = msg
        self.state = SessionState(
            session_id=self.agent.session_id,
            subject=self.cast.subject,
            is_new=bool(msg.content.get("new_session", True)),
            start_conversation=msg.conversation_id,
        )
        self.state.active_agents[self.cast.researcher] = None  # always told about the end
        self._send(msg.reply(Performative.AGREE))
        if self.state.is_new:
            self._order_supplement()
        else:
            await self._choose_mode()

    def _order_supplement(self) -> None:
        # ZlecenieUzupełnieniaBazy carries no goal (R2): the student gives it to the Researcher.
        order = self.agent.order(
            self.cast.researcher,
            G.ZLECENIE_UZUPELNIENIA_BAZY,
            {"subject": self.cast.subject, "new_session": True},
            "zlecenie",
        )
        self.session.active_agents[self.cast.researcher] = order.conversation_id
        self.awaiting = order
        self._send(order)

    async def on_zlecenie_uzupelnienia_bazy(self, msg: ACLMessage) -> None:
        self._reply_act(msg, Performative.AGREE, final=False)  # the result is still to come

    async def on_wynik_uzupelnienia(self, msg: ACLMessage) -> None:
        self._reply_act(msg, Performative.INFORM, Performative.FAILURE, final=True)
        if msg.performative is Performative.FAILURE:  # rule 12: failed initial supplement
            self._send(self.agent.gap_message(self.cast.student, self.session, self.cast.subject))
            await self._close(Termination.FAILURE)
            return
        await self._choose_mode()

    async def _choose_mode(self) -> None:
        query = self.agent.mode_query(self.cast.student, self.session)
        choice = await self.ask_exchange(query, G.WYBOR_TRYBU)
        mode = {"TUT": Mode.TUT, "MUT": Mode.MUT}.get(str(choice.content.get("mode", "")).upper())
        if mode is None:
            raise RuntimeError(f"Nadzorca: WybórTrybu: unknown mode {choice.content.get('mode')!r}")
        if mode is Mode.MUT:
            raise NotImplementedError("the prototype covers the TUT mode only")
        self.session.set_mode(mode)
        order = self.agent.order(
            self.cast.diagnostician, G.ZLECENIE_DIAGNOZY, {"subject": self.cast.subject}, "diag"
        )
        self.session.active_agents[self.cast.diagnostician] = order.conversation_id
        self.awaiting = order
        self._send(order)

    async def on_zlecenie_diagnozy(self, msg: ACLMessage) -> None:
        if msg.performative is Performative.AGREE:
            self._reply_act(msg, Performative.AGREE, final=False)
        else:  # the Diagnostyk's final inform closes the order (11.1)
            self._reply_act(msg, Performative.INFORM, final=True)
            for agent in msg.content.get("activated", []):
                self.session.active_agents[agent] = None  # told with inform, like the Tutor in TUT

    async def on_zgloszenie_opanowania_zakresu(self, msg: ACLMessage) -> None:
        await self._close(Termination.SUCCESS)

    async def _close(self, termination: Termination) -> None:
        """The single closing sequence: set the termination, tell the student and the agents."""
        self.session.close(termination)  # raises if the session was already closed
        closing = self.agent.close_messages(self.session, self.cast.student, start=self.start)
        for message in closing:
            self._send(message)
        self.finished.set_result(self.session)


class ResearcherActor(SessionActor):
    """Researcher (BADACZ): the supplement cycle, with every Werdykt awaited from the mailbox."""

    def __init__(self, name: str, router: MessageRouter, agent: ResearcherAgent, cast: Cast) -> None:
        super().__init__(name, router)
        self.agent = agent
        self.cast = cast
        self.closing: ACLMessage | None = None

    def _send(self, msg: ACLMessage) -> None:
        self.tell(msg.receiver, msg)

    async def on_zamkniecie_sesji(self, msg: ACLMessage) -> None:  # cancel of the order's conversation
        self.closing = msg

    async def on_przekazanie_materialow(self, msg: ACLMessage) -> None:
        """The Reviewer's ``agree`` (11.1): the Werdykt is still to come, nothing to do."""

    async def on_zlecenie_uzupelnienia_bazy(self, order: ACLMessage) -> None:
        self._send(order.reply(Performative.AGREE))
        # ProśbaOMateriały (query-ref) / PrzekazanieCeluiMateriałów (inform), in the order's conversation.
        query = self.agent.materials_query(self.cast.student, order.conversation_id)
        answer = await self.ask_exchange(query, G.PRZEKAZANIE_CELU_I_MATERIALOW)
        goal = str(answer.content["goal"])
        request = SupplementRequest(
            subject=self.cast.subject,
            goal=goal,
            topic=goal,
            initial=True,
            course_materials=[Material.model_validate(m) for m in answer.content.get("materials", [])],
        )
        self.agent.kb.remember_goal(self.cast.subject, goal)
        result = await self.run_cycle(request)
        # WynikUzupełnienia closes the order (11.1): inform on success, failure otherwise.
        self._send(
            order.reply(
                Performative.INFORM if result.success else Performative.FAILURE,
                result.model_dump(mode="json"),
                gaia_protocol=G.WYNIK_UZUPELNIENIA,
            )
        )

    async def run_cycle(self, request: SupplementRequest) -> SupplementResult:
        """CYKL: the loop of ``ResearcherAgent.run_cycle``, with the Werdykt arriving as a message.

        PrzekazanieMateriałów (request) -> agree -> Werdykt (inform), then the shared
        verdict handling (attempt counter, revision, next candidate).
        """
        conversation_id = new_conversation_id(self.cast.session_id, "weryf")
        attempts = 0  # ProwadzenieLicznikaPrób
        verdicts = []
        accepted: list[str] = []
        candidates = self.agent.find_candidates(request)  # PoszukiwanieMateriałów
        while candidates and attempts < self.agent.max_attempts:
            material = candidates.pop(0)
            while True:
                message = self.agent.material_message(
                    material, request, conversation_id, self.cast.reviewer
                )
                verdict = verdict_from_reply(await self.ask_exchange(message, G.WERDYKT))
                verdicts.append(verdict)
                if verdict.kind is VerdictKind.ACCEPTED:
                    accepted += verdict.fragment_ids
                    break
                material, attempts = self.agent.after_verdict(verdict, material, attempts)
                if material is None:
                    break  # rejected, or out of attempts: the next candidate
        return SupplementResult(
            success=bool(accepted),
            new_fragment_ids=accepted,
            attempts=attempts,
            verdicts=verdicts,
        )


class ReviewerActor(SessionActor):
    """Reviewer (RECENZENT): agrees, then verifies, writes to BWB and sends the verdict.

    11.1 maps PrzekazanieMateriałów / Werdykt onto ``request / (agree | refuse), inform``:
    the ``agree`` answers the request, the verdict is the ``inform`` that ends the
    conversation. Both carry the request's ``reply_with`` as ``in-reply-to``.
    """

    def __init__(self, name: str, router: MessageRouter, agent: ReviewerAgent) -> None:
        super().__init__(name, router)
        self.agent = agent

    async def on_przekazanie_materialow(self, msg: ACLMessage) -> None:
        self.tell(msg.sender, msg.reply(Performative.AGREE))  # the verification can start
        self.tell(msg.sender, self.agent.handle_material(msg))  # Werdykt (inform)


class DiagnosticianActor(SessionActor):
    """Diagnostyk: the interview, the gap list with BWB coverage, the hand-over to the Tutor."""

    def __init__(self, name: str, router: MessageRouter, agent: DiagnosticianAgent, cast: Cast) -> None:
        super().__init__(name, router)
        self.agent = agent
        self.cast = cast

    async def on_zamkniecie_sesji(self, msg: ACLMessage) -> None:  # cancel of the order's conversation
        self.closing = msg

    async def on_zlecenie_diagnozy(self, order: ACLMessage) -> None:
        self.tell(order.sender, order.reply(Performative.AGREE))
        goal = self.agent.kb.goal(self.cast.subject) or self.cast.subject
        questions = self.agent.prepare_interview(self.cast.subject, goal)  # PrzygotowanieWywiadu
        interview: list[InterviewItem] = []
        for number, question in enumerate(questions, start=1):
            query = ACLMessage(
                performative=Performative.QUERY_REF,
                sender=self.name,
                receiver=self.cast.student,
                protocol=InteractionProtocol.FIPA_QUERY,
                gaia_protocol=G.WYWIAD_DIAGNOSTYCZNY,
                conversation_id=f"{self.cast.session_id}-wywiad-{number}",
                content={"question": question, "number": number, "of": len(questions)},
            )
            answer = await self.ask_exchange(query, G.WYWIAD_DIAGNOSTYCZNY)
            item = InterviewItem(question=question, answer=str(answer.content["answer"]))
            item.analysis = self.agent.analyze_answer(goal, item)  # AnalizaOdpowiedzi
            interview.append(item)

        gaps = self.agent.determine_gaps(goal, interview)  # UstalenieListyLuk
        for gap in gaps:  # POKRYCIE+: every gap is checked against BWB before the hand-over
            covering = self.agent.check_coverage(self.cast.subject, gap)  # SprawdzeniePokryciaBWB
            if covering:
                gap.fragment_ids = [fragment.id for fragment in covering]
            else:  # a ŻądanieUzupełnienia is not part of the happy path
                gap.state = GapState.UNCOVERED

        # PrzekazanieListyLuk (inform): one-way, it starts the NAUCZYCIEL role.
        self.tell(
            self.cast.tutor,
            ACLMessage(
                performative=Performative.INFORM,
                sender=self.name,
                receiver=self.cast.tutor,
                protocol=InteractionProtocol.SINGLE,
                gaia_protocol=G.PRZEKAZANIE_LISTY_LUK,
                conversation_id=new_conversation_id(self.cast.session_id, "luki"),
                content={"gaps": [gap.model_dump(mode="json") for gap in gaps]},
            ),
        )
        # The final inform closes ZlecenieDiagnozy (FIPA-Request) and tells the Nadzorca
        # which agent the diagnosis activated, so that it gets ZamknięcieSesji.
        done = order.reply(
            Performative.INFORM, {"done": True, "gaps": len(gaps), "activated": [self.cast.tutor]}
        )
        self.tell(order.sender, done)


class TutorActor(SessionActor):
    """Tutor, role NAUCZYCIEL: KROK* until every gap is mastered or marked uncovered."""

    def __init__(
        self, name: str, router: MessageRouter, agent: TutorAgent, cast: Cast, settings: Settings
    ) -> None:
        super().__init__(name, router)
        self.agent = agent
        self.cast = cast
        self.settings = settings
        self.decisions: list[tuple[StepDecision, str]] = []
        self.closing: ACLMessage | None = None

    async def on_zamkniecie_sesji(self, msg: ACLMessage) -> None:  # inform: the Tutor was not ordered
        self.closing = msg

    async def on_przekazanie_listy_luk(self, msg: ACLMessage) -> None:
        gaps = [Gap.model_validate(g) for g in msg.content["gaps"]]
        while True:  # KROK*
            open_gaps = [gap for gap in gaps if gap.state is GapState.OPEN]
            if not open_gaps:  # ZgłoszenieOpanowaniaZakresu: no gap is open any more
                self._report_scope({gap.topic: gap.state.value for gap in gaps})
                return
            gap = open_gaps[0]
            fragments = self._covering_fragments(gap)  # PrzygotowanieKroku: accepted fragments only
            if not fragments:  # LUKA (UZUPEŁNIENIE needs a ŻądanieUzupełnienia: not in the happy path)
                self._announce_gap(gap, "Brak zweryfikowanych materiałów w bazie wiedzy.")
                continue
            step = self.agent.prepare_step(gap, fragments)
            await self._teach(gap, step, fragments)

    async def _teach(self, gap: Gap, step: LearningStep, fragments: list[Fragment]) -> None:
        """NAUCZANIE: KrokNauki . KontrolaZrozumienia . DecyzjaOKolejnymKroku."""
        conversation = new_conversation_id(self.cast.session_id, "krok")
        self.tell(  # KrokNauki (inform): the step with its sources from BWB
            self.cast.student,
            ACLMessage(
                performative=Performative.INFORM,
                sender=self.name,
                receiver=self.cast.student,
                protocol=InteractionProtocol.SINGLE,
                gaia_protocol=G.KROK_NAUKI,
                conversation_id=conversation,
                content={"step": step.content, "sources": [fragment.citation() for fragment in fragments]},
            ),
        )
        query = ACLMessage(
            performative=Performative.QUERY_REF,
            sender=self.name,
            receiver=self.cast.student,
            protocol=InteractionProtocol.FIPA_QUERY,
            gaia_protocol=G.KONTROLA_ZROZUMIENIA,
            conversation_id=conversation,
            content={"question": step.control_question},
        )
        answer = await self.ask_exchange(query, G.KONTROLA_ZROZUMIENIA)
        decision, feedback = self.agent.decide(step, str(answer.content["answer"]))
        self.decisions.append((decision, feedback))
        gap.steps_taken += 1
        if decision is StepDecision.MASTERED:  # AktualizacjaListyLuk
            gap.state, gap.fragment_ids = GapState.MASTERED, step.sources
        elif decision is StepDecision.DEEPEN:
            gap.depth += 1
        elif gap.steps_taken >= self.settings.max_steps_per_gap:
            self._announce_gap(gap, "Nie udało się potwierdzić opanowania w limicie kroków.")

    def _covering_fragments(self, gap: Gap) -> list[Fragment]:
        """The fragments the Diagnostyk recorded for the gap, plus a fresh coverage search."""
        fragments = self.agent.known_fragments(gap.fragment_ids)
        found = self.agent.coverage(self.cast.subject, f"{gap.topic} {gap.description}")
        known = {fragment.id for fragment in fragments}
        fragments += [fragment for fragment in found if fragment.id not in known]
        return fragments[:4]

    def _report_scope(self, states: dict[str, str]) -> None:
        """ZgłoszenieOpanowaniaZakresu (inform) to the Nadzorca: it ends the session with success."""
        self.tell(
            self.cast.supervisor,
            ACLMessage(
                performative=Performative.INFORM,
                sender=self.name,
                receiver=self.cast.supervisor,
                protocol=InteractionProtocol.SINGLE,
                gaia_protocol=G.ZGLOSZENIE_OPANOWANIA_ZAKRESU,
                conversation_id=new_conversation_id(self.cast.session_id, "zakres"),
                content={"gaps": states},
            ),
        )

    def _announce_gap(self, gap: Gap, reason: str) -> None:
        """LUKA: KomunikatLuki to the student; the session goes on."""
        gap.state = GapState.UNCOVERED
        self.tell(
            self.cast.student,
            ACLMessage(
                performative=Performative.INFORM,
                sender=self.name,
                receiver=self.cast.student,
                protocol=InteractionProtocol.SINGLE,
                gaia_protocol=G.KOMUNIKAT_LUKI,
                conversation_id=new_conversation_id(self.cast.session_id, "luka"),
                content={"topic": gap.topic, "reason": reason},
            ),
        )


# ---------------------------------------------------------------------------
# The happy path as a table (Report B, ch. 5 and 11.1) and the checks
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Act:
    """One message of the happy path, as chapter 11.1 maps it onto FIPA-ACL."""

    exchange: int  # 1..13, the order of the prototype section of docs/plan.md
    gaia: GaiaProtocol
    sender: AgentType
    receiver: AgentType
    performative: Performative
    protocol: InteractionProtocol
    reply: bool = False
    """A reply act: it carries the conversation-id of the request it answers and an
    ``in_reply_to`` equal to the request's ``reply_with``."""


def _exchange(
    exchange: int,
    gaia: GaiaProtocol,
    protocol: InteractionProtocol,
    sender: AgentType,
    receiver: AgentType,
    request: Performative,
    *replies: Performative,
) -> list[Act]:
    """An initiating act followed by its reply acts, which go the other way.

    Every reply carries the Gaia protocol of the exchange; a reply with its own
    name (Werdykt for PrzekazanieMateriałów) is written out by hand instead.
    """
    acts = [Act(exchange, gaia, sender, receiver, request, protocol)]
    acts += [Act(exchange, gaia, receiver, sender, act, protocol, reply=True) for act in replies]
    return acts


def _single(exchange: int, gaia: GaiaProtocol, sender: AgentType, receiver: AgentType) -> Act:
    return Act(exchange, gaia, sender, receiver, Performative.INFORM, InteractionProtocol.SINGLE)


STU, NAD, RES, REV, DIA, TUT = (
    AgentType.STUDENT,
    AgentType.SUPERVISOR,
    AgentType.RESEARCHER,
    AgentType.REVIEWER,
    AgentType.DIAGNOSTICIAN,
    AgentType.TUTOR,
)
REQUEST, QUERY = InteractionProtocol.FIPA_REQUEST, InteractionProtocol.FIPA_QUERY

MATERIAL_ROUND = [  # PrzekazanieMateriałów (request) / agree / Werdykt (inform), 11.1
    Act(4, G.PRZEKAZANIE_MATERIALOW, RES, REV, Performative.REQUEST, REQUEST),
    Act(4, G.PRZEKAZANIE_MATERIALOW, REV, RES, Performative.AGREE, REQUEST, reply=True),
    Act(4, G.WERDYKT, REV, RES, Performative.INFORM, REQUEST, reply=True),
]
INTERVIEW_ROUND = _exchange(  # WywiadDiagnostyczny (query-ref) / inform (odp.)
    8, G.WYWIAD_DIAGNOSTYCZNY, QUERY, DIA, STU, Performative.QUERY_REF, Performative.INFORM
)

CHOREOGRAPHY: list[Act] = [
    *_exchange(1, G.START_SESJI, REQUEST, STU, NAD, Performative.REQUEST, Performative.AGREE),
    *_exchange(
        2, G.ZLECENIE_UZUPELNIENIA_BAZY, REQUEST, NAD, RES, Performative.REQUEST, Performative.AGREE
    ),
    # 3. One FIPA-Query with two names: ProśbaOMateriały (query-ref) is answered by
    #    PrzekazanieCeluiMateriałów (inform).
    Act(3, G.PROSBA_O_MATERIALY, RES, STU, Performative.QUERY_REF, QUERY),
    Act(3, G.PRZEKAZANIE_CELU_I_MATERIALOW, STU, RES, Performative.INFORM, QUERY, reply=True),
    *MATERIAL_ROUND,  # 4. the course material
    *MATERIAL_ROUND,  # 4. the external material from the catalog
    # 5. WynikUzupełnienia closes the order of exchange 2.
    Act(5, G.WYNIK_UZUPELNIENIA, RES, NAD, Performative.INFORM, REQUEST, reply=True),
    *_exchange(6, G.WYBOR_TRYBU, QUERY, NAD, STU, Performative.QUERY_REF, Performative.INFORM),
    *_exchange(7, G.ZLECENIE_DIAGNOZY, REQUEST, NAD, DIA, Performative.REQUEST, Performative.AGREE),
    *INTERVIEW_ROUND,  # 8. question 1
    *INTERVIEW_ROUND,  # 8. question 2
    _single(9, G.PRZEKAZANIE_LISTY_LUK, DIA, TUT),
    # 7 again: after PrzekazanieListyLuk the Diagnostyk closes the order with an inform.
    Act(7, G.ZLECENIE_DIAGNOZY, DIA, NAD, Performative.INFORM, REQUEST, reply=True),
    _single(10, G.KROK_NAUKI, TUT, STU),
    *_exchange(11, G.KONTROLA_ZROZUMIENIA, QUERY, TUT, STU, Performative.QUERY_REF, Performative.INFORM),
    _single(12, G.ZGLOSZENIE_OPANOWANIA_ZAKRESU, TUT, NAD),
    # 13. ZamknięcieSesji: to the student (it closes StartSesji), then to every active
    # agent: cancel for the conversations the Nadzorca opened, inform for the others.
    Act(13, G.ZAMKNIECIE_SESJI, NAD, STU, Performative.INFORM, REQUEST, reply=True),
    Act(13, G.ZAMKNIECIE_SESJI, NAD, RES, Performative.CANCEL, REQUEST),
    Act(13, G.ZAMKNIECIE_SESJI, NAD, DIA, Performative.CANCEL, REQUEST),
    Act(13, G.ZAMKNIECIE_SESJI, NAD, TUT, Performative.INFORM, REQUEST),  # not ordered: inform
]
"""The happy path message by message, in routing order.

PrzekazanieMateriałów / Werdykt appears once per verified material (here: the course
material and one external one) and WywiadDiagnostyczny once per question; the other
exchanges appear once.
"""

EXCHANGES = list(range(1, 14))
"""The exchanges of the happy path, in the order of the plan."""


@dataclass(frozen=True)
class Criterion:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class PrototypeRun:
    """What one prototype run produced; :attr:`ok` is the conjunction of the criteria."""

    criteria: list[Criterion]
    records: list[MessageRecord]
    dead_letters: list[DeadLetter]
    state: SessionState | None
    llm_calls: list[str]
    fragments: int
    foreign_llm: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(criterion.ok for criterion in self.criteria)

    @property
    def failed(self) -> list[Criterion]:
        return [criterion for criterion in self.criteria if not criterion.ok]

    @property
    def messages(self) -> list[ACLMessage]:
        return [record.message for record in self.records]


def role(name: str) -> str:
    """The agent type of an instance name, e.g. ``Researcher-s1`` -> ``Researcher``."""
    return name.split("-", 1)[0]


def _request_of(message: ACLMessage, earlier: list[ACLMessage]) -> ACLMessage | None:
    """The request ``message`` answers: the last earlier message of the same conversation
    from its receiver that is not itself a reply."""
    for other in reversed(earlier):
        if (
            other.conversation_id == message.conversation_id
            and other.sender == message.receiver
            and other.in_reply_to is None
        ):
            return other
    return None


def check_termination(state: SessionState | None) -> Criterion:
    if state is None:
        return Criterion("the session ended with termination 'sukces'", False, "the session never closed")
    return Criterion(
        "the session ended with termination 'sukces'",
        state.termination is Termination.SUCCESS,
        f"zakończenie = {state.termination.value}, tryb = {state.mode.value}",
    )


def check_knowledge_base(fragments: int) -> Criterion:
    return Criterion(
        "the knowledge base contains at least one accepted fragment",
        fragments >= 1,
        f"{fragments} accepted fragment(s) in BWB",
    )


def _show(gaia: Any, sender: str, receiver: str, performative: Any, protocol: Any) -> str:
    return f"{gaia.value} {sender} -> {receiver} ({performative.value}, {protocol.value})"


def check_choreography(records: list[MessageRecord]) -> Criterion:
    """Every message of :data:`CHOREOGRAPHY`, in order, with sender, receiver, performative."""
    name = f"the message log shows the {len(EXCHANGES)} exchanges in order"
    actual = [
        (r.message.gaia_protocol, role(r.message.sender), role(r.message.receiver),
         r.message.performative, r.message.protocol)
        for r in records
    ]
    expected = [
        (act.gaia, act.sender.value, act.receiver.value, act.performative, act.protocol)
        for act in CHOREOGRAPHY
    ]
    if actual == expected:
        return Criterion(name, True, f"{len(actual)} messages, senders, receivers and acts as in 11.1")
    index = next(
        (i for i, (a, e) in enumerate(zip(actual, expected)) if a != e),
        min(len(actual), len(expected)),
    )
    got = _show(*actual[index]) if index < len(actual) else "nothing"
    want = _show(*expected[index]) if index < len(expected) else "nothing"
    return Criterion(name, False, f"first difference at message {index + 1}: got {got}, expected {want}")


def check_pairing(records: list[MessageRecord]) -> Criterion:
    """Chapter 11.2: a reply carries the conversation-id of its request and an
    ``in_reply_to`` equal to the request's ``reply_with``.

    Two things are checked: every message with an ``in_reply_to`` answers the last
    request of its conversation (a message from its receiver that is not a reply), and
    every act that is a reply in :data:`CHOREOGRAPHY` (same position and Gaia protocol
    in the log) has an ``in_reply_to``."""
    name = "every reply is paired with its request (same conversation-id, in-reply-to = reply-with)"
    problems: list[str] = []
    earlier: list[ACLMessage] = []
    for index, record in enumerate(records):
        message = record.message
        at = f"message {index + 1} ({message.summary()})"
        if message.in_reply_to is not None:
            request = _request_of(message, earlier)
            if request is None or request.reply_with != message.in_reply_to:
                problems.append(f"{at} answers no request of its conversation")
        elif (
            index < len(CHOREOGRAPHY)
            and CHOREOGRAPHY[index].reply
            and CHOREOGRAPHY[index].gaia is message.gaia_protocol
        ):
            problems.append(f"{at} is a reply act without in-reply-to")
        earlier.append(message)
    return Criterion(name, not problems, "; ".join(problems) or "all replies paired")


def check_dead_letters(dead_letters: list[DeadLetter]) -> Criterion:
    detail = ", ".join(
        f"{letter.message.summary()} ({letter.reason.value})" for letter in dead_letters
    )
    return Criterion("there are no dead letters", not dead_letters, detail or "none")


def check_stub_llm(stub: StubLLM, foreign: list[str]) -> Criterion:
    name = "the StubLLM was the only LLM"
    detail = f"calls: {', '.join(stub.schemas)}"
    ok = stub.schemas == EXPECTED_LLM_CALLS and not foreign
    if foreign:
        detail += f"; other clients used: {', '.join(foreign)}"
    if stub.schemas != EXPECTED_LLM_CALLS:
        detail += f"; expected: {', '.join(EXPECTED_LLM_CALLS)}"
    return Criterion(name, ok, detail)


def check_run(
    records: list[MessageRecord],
    dead_letters: list[DeadLetter],
    state: SessionState | None,
    fragments: int,
) -> list[Criterion]:
    """The success criteria of the plan, each reported on its own."""
    return [
        check_termination(state),
        check_knowledge_base(fragments),
        check_choreography(records),
        check_pairing(records),
        check_dead_letters(dead_letters),
    ]


# ---------------------------------------------------------------------------
# Running the prototype
# ---------------------------------------------------------------------------


def _print_message(out: TextIO, record: MessageRecord, exchange_of: dict[int, int]) -> None:
    message = record.message
    exchange = exchange_of.get(record.seq, "?")
    out.write(
        f"\n--- #{record.seq}  exchange {exchange}  {message.summary()}  [{message.protocol.value}"
        f"{'' if record.delivered else ', DEAD LETTER: ' + str(record.reason)}]\n"
    )
    out.write(message.render() + "\n")
    out.write(
        f"    conversation-id={message.conversation_id}  reply-with={message.reply_with}  "
        f"in-reply-to={message.in_reply_to or '-'}\n"
    )


def _table(records: list[MessageRecord]) -> str:
    head = (
        f"{'seq':>3}  {'#':>2}  {'Gaia protocol':<28}  {'sender -> receiver':<29}  "
        f"{'act':<8}  {'FIPA protocol':<13}  {'conversation-id':<20}  reply-with / in-reply-to"
    )
    lines = ["Message log (agent names without their -session / -subject suffix)", head, "-" * len(head)]
    for index, record in enumerate(records):
        message = record.message
        exchange = CHOREOGRAPHY[index].exchange if index < len(CHOREOGRAPHY) else None
        pairing = (
            f"{message.in_reply_to} (reply)"
            if message.in_reply_to
            else f"{message.reply_with}"
        )
        lines.append(
            f"{record.seq:>3}  {exchange if exchange else '-':>2}  {message.gaia_protocol.value:<28}  "
            f"{role(message.sender) + ' -> ' + role(message.receiver):<29}  "
            f"{message.performative.value:<8}  {message.protocol.value:<13}  "
            f"{message.conversation_id:<20}  {pairing}"
        )
    return "\n".join(lines)


async def _drain(system: ActorSystem, names: list[str]) -> None:
    """Let every actor process what is still in its mailbox (the closing messages)."""
    for _ in range(1000):
        sizes = [system.instance(name).mailbox.size for name in names if system.instance(name)]
        if not any(sizes):
            break
        await asyncio.sleep(0)
    for _ in range(5):  # handlers of the last messages run to completion
        await asyncio.sleep(0)


async def run(
    *,
    out: TextIO | None = None,
    quiet: bool = False,
    stub: StubLLM | None = None,
    session_id: str = SESSION_ID,
    subject: str = SUBJECT,
    timeout: float = 30.0,
) -> PrototypeRun:
    """Run one TUT session on the actor runtime and check it.

    ``out`` receives the live dump of every routed message and, at the end, the
    summary of :func:`report` (stdout by default); ``quiet`` leaves out the dump.
    ``stub`` replaces the default scenario (e.g. ``StubLLM(accept_materials=False)``
    for a failing session). Nothing depends on wall-clock time except ``timeout``,
    which only ends a session that stalled.
    """
    out = sys.stdout if out is None else out
    stub = stub if stub is not None else StubLLM()
    cast = Cast(session_id, subject)
    settings = Settings()
    script = StudentScript(
        materials=[m.model_dump(mode="json") for m in load_course_materials([LECTURE])]
    )
    exchange_of = {index + 1: act.exchange for index, act in enumerate(CHOREOGRAPHY)}
    kb = KnowledgeBase(":memory:")

    with no_real_llm() as foreign:
        async with ActorSystem() as system:
            finished: asyncio.Future[SessionState] = asyncio.get_running_loop().create_future()
            supervisor = SupervisorAgent(session_id)
            researcher = ResearcherAgent(session_id, stub, BestCatalogHit(StaticCatalogSearch()), kb)
            reviewer = ReviewerAgent(subject, stub, kb)
            diagnostician = DiagnosticianAgent(
                session_id,
                stub,
                kb,
                max_questions=settings.max_interview_questions,
                max_gaps=settings.max_gaps,
                coverage_min_score=settings.coverage_min_score,
            )
            tutor = TutorAgent(session_id, stub, kb, coverage_min_score=settings.coverage_min_score)

            if not quiet:
                system.router.subscribe(lambda record: _print_message(out, record, exchange_of))
            agents = system.add_supervisor("agents")
            agents.spawn(cast.researcher, ResearcherActor, researcher, cast)
            agents.spawn(cast.reviewer, ReviewerActor, reviewer)
            agents.spawn(cast.diagnostician, DiagnosticianActor, diagnostician, cast)
            agents.spawn(cast.tutor, TutorActor, tutor, cast, settings)
            system.spawn(cast.supervisor, SupervisorActor, supervisor, cast, finished)
            system.spawn(cast.student, StudentActor, cast, script)  # its startup opens the session

            # The session ends with ZamknięcieSesji. The run also ends when the supervision
            # tree gives up, or after ``timeout`` (a session that stalled).
            gave_up = asyncio.ensure_future(system.wait())
            await asyncio.wait({finished, gave_up}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            state = finished.result() if finished.done() else None
            await _drain(system, cast.names)
            records = system.message_log.records()
            dead_letters = list(system.dead_letters)
            fragments = kb.count(subject)
        await asyncio.gather(gave_up, return_exceptions=True)  # done: the system has stopped

    result = PrototypeRun(
        criteria=[
            Criterion(
                "the session closed (ZamknięcieSesji was sent)",
                state is not None,
                f"zakończenie = {state.termination.value}"
                if state
                else f"none within {timeout} s (stalled, or the supervision tree gave up)",
            ),
            *check_run(records, dead_letters, state, fragments),
            check_stub_llm(stub, foreign),
        ],
        records=records,
        dead_letters=dead_letters,
        state=state,
        llm_calls=stub.schemas,
        fragments=fragments,
        foreign_llm=foreign,
    )
    out.write(report(result) + "\n")
    return result


def report(result: PrototypeRun) -> str:
    """The summary of a run: the message table, the final state and every criterion."""
    lines = ["", _table(result.records), ""]
    session = result.state
    if session is None:
        lines.append("Final session state: none (the session never closed)")
    else:
        lines.append("Final session state (owned by Nadzorca):")
        for key, value in session.model_dump().items():
            lines.append(f"  {key} = {value}")
    lines += [
        f"BWB: {result.fragments} accepted fragment(s)",
        f"LLM calls (StubLLM): {', '.join(result.llm_calls) or 'none'}",
        "Success criteria:",
    ]
    for criterion in result.criteria:
        lines.append(f"  [{'ok' if criterion.ok else 'FAIL'}] {criterion.name} -- {criterion.detail}")
    lines.append("RESULT: " + ("SUCCESS" if result.ok else "FAILURE"))
    return "\n".join(lines)


def main(argv: list[str] | None = None, *, stub: StubLLM | None = None) -> int:
    """Entry point of ``python -m prototype``; returns the exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m prototype", description="Run one TUT session of the tutor on the actor runtime."
    )
    parser.add_argument("--quiet", action="store_true", help="print the table and the checks only")
    args = parser.parse_args(argv)
    result = asyncio.run(run(quiet=args.quiet, stub=stub))  # prints the summary
    return 0 if result.ok else 1
