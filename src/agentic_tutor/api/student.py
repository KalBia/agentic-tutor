"""AgentStudenta as an actor: the STUDENT role for a person at the web page (Report B, 10.1.2).

It translates. ACL messages of the other agents become messages for the page (``emit``), and
what the student does becomes ACL messages. Its public methods are called by the connection
from the event loop; they never wait.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from agentic_tutor.acl import (
    ACLMessage,
    GaiaProtocol,
    InteractionProtocol,
    Performative,
    new_conversation_id,
)
from agentic_tutor.agents.tutor import STEP_LIMIT_REASON
from agentic_tutor.api import protocol as p
from agentic_tutor.ontology import Material, Mode, StepDecision, Termination
from agentic_tutor.orchestrator import Actor, MessageRouter

_CITATION = re.compile(r"\[([^\]]+)\] (.*)", re.DOTALL)  # Fragment.citation()


class RejectedError(Exception):
    """The student may not do this now; nothing was sent."""

    def __init__(self, reason: p.ErrorReason, detail: str, *, about: str | None = None) -> None:
        super().__init__(detail)
        self.error = p.Error(reason=reason, detail=detail, id=about)


class StudentActor(Actor):
    """Spawn it without restarts: a new instance would not know what the page has been shown."""

    def __init__(
        self,
        name: str,
        router: MessageRouter,
        *,
        session_id: str,
        supervisor: str,
        tutor: str,
        reviewer: str,
        new: bool,
        goal: str,
        materials: list[Material],
        emit: Callable[[p.ServerMessage], None],
    ) -> None:
        super().__init__(name, router)
        self.session_id = session_id
        self.supervisor = supervisor
        self.tutor = tutor
        self.reviewer = reviewer
        self.new = new
        self.goal = goal
        self.materials = materials
        self.emit = emit
        self.mode = Mode.NONE
        self.ending = False
        self._start: ACLMessage | None = None
        self._open: dict[str, ACLMessage] = {}  # asked by the agents, not answered yet
        self._asked: set[str] = set()  # a restarted Nadzorca may ask the same again
        self._questions: dict[str, str] = {}  # reply_with -> id given by the page
        self._shown: set[str] = set()  # ids of the fragments the student has seen
        self._reports: dict[str, str] = {}  # reply_with -> fragment id

    # -- what the student does ---------------------------------------------

    async def startup(self) -> None:
        self._start = self._message(
            self.supervisor, GaiaProtocol.START_SESJI, "sesja", {"new_session": self.new}
        )
        self._send(self._start)
        if self.ending:  # requested before the actor got its turn
            self._send_end(self._start)

    def choose_mode(self, query_id: str, mode: str) -> None:
        self._reply(query_id, GaiaProtocol.WYBOR_TRYBU, {"mode": mode})
        self.mode = Mode(mode)

    def answer(self, query_id: str, text: str | None) -> None:
        self._reply(query_id, None, None if text is None else {"answer": text})

    def ask_question(self, question_id: str, text: str) -> None:
        self._check_not_ending(question_id)
        if self.mode is not Mode.MUT:
            raise RejectedError("wrong_mode", "questions are answered only in MUT", about=question_id)
        msg = self._message(
            self.tutor, GaiaProtocol.PYTANIE, "pytanie", {"question": text}, query=True
        )
        self._questions[str(msg.reply_with)] = question_id
        if not self._send(msg):
            self._fail_question(msg.reply_with)

    def report(self, fragment_id: str, description: str) -> None:
        """ZgłoszenieNiespójności: safety of STUDENT, only a source that was shown."""
        self._check_not_ending(fragment_id)
        if fragment_id not in self._shown:
            raise RejectedError("source_not_shown", "this source was not shown", about=fragment_id)
        msg = self._message(
            self.reviewer,
            GaiaProtocol.ZGLOSZENIE_NIESPOJNOSCI,
            "niespojnosc",
            {"fragment_id": fragment_id, "description": description},
        )
        self._reports[str(msg.reply_with)] = fragment_id
        if not self._send(msg):
            self._close_report(msg.reply_with, "failed")

    def end(self) -> None:
        """ZakończenieSesji, once, and never before StartSesji: the Nadzorca would ignore it."""
        if self.ending:
            return
        self.ending = True
        if self._start is not None:
            self._send_end(self._start)

    # -- what the agents say -----------------------------------------------

    async def on_start_sesji(self, msg: ACLMessage) -> None:
        """The ``agree`` of the Nadzorca: nothing to show."""

    async def on_prosba_o_materialy(self, msg: ACLMessage) -> None:
        content = {"goal": self.goal, "materials": [m.model_dump(mode="json") for m in self.materials]}
        gaia = GaiaProtocol.PRZEKAZANIE_CELU_I_MATERIALOW
        self._send(msg.reply(Performative.INFORM, content, gaia_protocol=gaia))

    async def on_wybor_trybu(self, msg: ACLMessage) -> None:
        if (query_id := self._opened(msg)) is not None:
            self.emit(p.ModeQuery(id=query_id))

    async def on_wywiad_diagnostyczny(self, msg: ACLMessage) -> None:
        if (query_id := self._opened(msg)) is not None:
            c = msg.content
            self.emit(
                p.InterviewQuestion(id=query_id, text=c["question"], number=c["number"], of=c["of"])
            )

    async def on_krok_nauki(self, msg: ACLMessage) -> None:
        self.emit(p.LearningStepShown(text=msg.content["step"], sources=self._sources(msg)))

    async def on_kontrola_zrozumienia(self, msg: ACLMessage) -> None:
        if msg.performative is Performative.INFORM:  # docs/design.md, decision 2
            decision = StepDecision(msg.content["decision"])
            self.emit(p.Feedback(decision=decision, text=msg.content["feedback"]))
        elif (query_id := self._opened(msg)) is not None:
            self.emit(p.ControlQuestion(id=query_id, text=msg.content["question"]))

    async def on_odpowiedz(self, msg: ACLMessage) -> None:
        if msg.performative is not Performative.INFORM:
            self._fail_question(msg.in_reply_to)
        elif (question_id := self._questions.pop(str(msg.in_reply_to), None)) is not None:
            self.emit(
                p.AnswerShown(id=question_id, text=msg.content["answer"], sources=self._sources(msg))
            )

    async def on_pytanie(self, msg: ACLMessage) -> None:
        """A ``refuse`` of the Tutor."""
        self._fail_question(msg.in_reply_to)

    async def on_komunikat_luki(self, msg: ACLMessage) -> None:
        question_id = self._questions.pop(str(msg.in_reply_to), None)
        if question_id is not None:
            cause = "question"
        elif msg.sender == self.supervisor:
            cause = "goal"
        else:
            cause = "step_limit" if msg.content.get("reason") == STEP_LIMIT_REASON else "no_materials"
        self.emit(p.Gap(topic=msg.content["topic"], cause=cause, id=question_id))

    async def on_zgloszenie_niespojnosci(self, msg: ACLMessage) -> None:
        if msg.performative is not Performative.AGREE:
            self._close_report(msg.in_reply_to, "refused", str(msg.content.get("reason") or ""))

    async def on_wynik_ponownej_weryfikacji(self, msg: ACLMessage) -> None:
        if msg.performative is not Performative.INFORM:
            self._close_report(msg.in_reply_to, "failed")
            return
        outcome = "withdrawn" if msg.content["outcome"] == "wycofany" else "kept"
        self._close_report(msg.in_reply_to, outcome, msg.content["justification"])

    async def on_zamkniecie_sesji(self, msg: ACLMessage) -> None:
        self.ending = True
        termination = Termination(msg.content["termination"])
        self.emit(p.SessionClosed(termination=termination, error=msg.content.get("reason")))

    # -- helpers -----------------------------------------------------------

    def _check_not_ending(self, about: str) -> None:
        if self.ending:
            raise RejectedError("session_ending", "the session is being closed", about=about)

    def _opened(self, msg: ACLMessage) -> str | None:
        """Remember a query of an agent; None when it is a repeat."""
        query_id = str(msg.reply_with)
        if query_id in self._asked:
            return None
        self._asked.add(query_id)
        self._open[query_id] = msg
        return query_id

    def _reply(self, query_id: str, gaia: GaiaProtocol | None, content: dict | None) -> None:
        """``gaia``: the only protocol this reply may answer; None means a question with a text."""
        self._check_not_ending(query_id)
        query = self._open.get(query_id)
        is_mode_query = query is not None and query.gaia_protocol is GaiaProtocol.WYBOR_TRYBU
        if query is None or is_mode_query is not (gaia is GaiaProtocol.WYBOR_TRYBU):
            raise RejectedError("not_open", "this question is not open", about=query_id)
        del self._open[query_id]
        # A refuse has no "answer": the Diagnostyk and the Tutor read it as not knowing.
        performative = Performative.REFUSE if content is None else Performative.INFORM
        self._send(query.reply(performative, content))

    def _sources(self, msg: ACLMessage) -> list[p.Source]:
        cited = [_CITATION.fullmatch(citation) for citation in msg.content["sources"]]
        sources = [p.Source(id=match[1], source=match[2]) for match in cited if match]
        self._shown.update(source.id for source in sources)
        return sources

    def _fail_question(self, reply_with: str | None) -> None:
        if (question_id := self._questions.pop(str(reply_with), None)) is not None:
            self.emit(p.QuestionFailed(id=question_id))

    def _close_report(self, reply_with: str | None, outcome: str, text: str = "") -> None:
        if (fragment_id := self._reports.pop(str(reply_with), None)) is not None:
            self.emit(p.InconsistencyResult(fragment_id=fragment_id, outcome=outcome, text=text))

    def _message(
        self, receiver: str, gaia: GaiaProtocol, kind: str, content: dict, *, query: bool = False
    ) -> ACLMessage:
        return ACLMessage(
            performative=Performative.QUERY_REF if query else Performative.REQUEST,
            sender=self.name,
            receiver=receiver,
            protocol=InteractionProtocol.FIPA_QUERY if query else InteractionProtocol.FIPA_REQUEST,
            gaia_protocol=gaia,
            conversation_id=new_conversation_id(self.session_id, kind),
            content=content,
        )

    def _send_end(self, start: ACLMessage) -> None:
        """A ``cancel`` in the conversation of StartSesji (11.1)."""
        end = {
            "performative": Performative.CANCEL,
            "gaia_protocol": GaiaProtocol.ZAKONCZENIE_SESJI,
            "reply_with": None,
            "content": {},
        }
        self._send(start.model_copy(update=end))

    def _send(self, msg: ACLMessage) -> bool:
        return self.tell(msg.receiver, msg)
