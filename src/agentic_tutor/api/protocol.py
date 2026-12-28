"""Messages of ``WS /api/ws/session``: what the page and AgentStudenta say to each other.

Every frame is a flat JSON object with a ``type``. The agents speak on their own, so the
server sends any number of messages at any time. A question of the server has an ``id``,
which its answer repeats; a question of the student carries an ``id`` chosen by the page.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from agentic_tutor.ontology import StepDecision, Termination

Id = Annotated[str, StringConstraints(min_length=1, max_length=100)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20_000)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2_000)]
SubjectName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class _Frame(BaseModel):
    model_config = ConfigDict(frozen=True)


# -- page -> server --------------------------------------------------------


class StartSession(_Frame):
    """The first message of a connection. ``new``: search for materials (rule 2: a new goal);
    otherwise ``goal`` is one of the earlier goals of the subject."""

    type: Literal["start_session"] = "start_session"
    subject: SubjectName
    goal: ShortText
    new: bool = True
    materials: list[Id] = Field(default_factory=list, max_length=100)  # ids from POST /api/materials


class ChooseMode(_Frame):
    type: Literal["choose_mode"] = "choose_mode"
    id: Id
    mode: Literal["TUT", "MUT"]


class Answer(_Frame):
    """To an interview or a control question; ``text: null`` means "I do not know"."""

    type: Literal["answer"] = "answer"
    id: Id
    text: Text | None


class Question(_Frame):
    type: Literal["question"] = "question"
    id: Id
    text: Text


class ReportInconsistency(_Frame):
    type: Literal["report_inconsistency"] = "report_inconsistency"
    fragment_id: Id
    description: Text


class EndSession(_Frame):
    type: Literal["end_session"] = "end_session"


class Ping(_Frame):
    type: Literal["ping"] = "ping"


ClientMessage = Annotated[
    StartSession | ChooseMode | Answer | Question | ReportInconsistency | EndSession | Ping,
    Field(discriminator="type"),
]
CLIENT_MESSAGE_TYPES = frozenset(
    {"start_session", "choose_mode", "answer", "question", "report_inconsistency", "end_session", "ping"}
)


# -- server -> page --------------------------------------------------------


class Source(_Frame):
    """A fragment a step or an answer is built from."""

    id: str
    source: str  # "<file name>#<part>" or a URL


class SessionStarted(_Frame):
    type: Literal["session_started"] = "session_started"
    session_id: str


class SourceProgress(_Frame):
    """A material on its way to the knowledge base; ``failed``: it could not be verified."""

    type: Literal["source_progress"] = "source_progress"
    source: str
    status: Literal["checking", "accepted", "rejected", "failed"]


class ModeQuery(_Frame):
    type: Literal["mode_query"] = "mode_query"
    id: str


class InterviewQuestion(_Frame):
    type: Literal["interview_question"] = "interview_question"
    id: str
    text: str
    number: int
    of: int


class LearningStepShown(_Frame):
    type: Literal["learning_step"] = "learning_step"
    text: str
    sources: list[Source]


class ControlQuestion(_Frame):
    type: Literal["control_question"] = "control_question"
    id: str
    text: str


class Feedback(_Frame):
    type: Literal["feedback"] = "feedback"
    decision: StepDecision
    text: str


class AnswerShown(_Frame):
    """The answer to the student's question ``id``."""

    type: Literal["answer"] = "answer"
    id: str
    text: str
    sources: list[Source]


class QuestionFailed(_Frame):
    """A technical failure: it says nothing about the materials."""

    type: Literal["question_failed"] = "question_failed"
    id: str


class Gap(_Frame):
    """KomunikatLuki. ``goal``: no materials for the whole goal, the session ends;
    ``question``: the question ``id`` cannot be answered; the others concern a topic of TUT."""

    type: Literal["gap"] = "gap"
    topic: str
    cause: Literal["goal", "no_materials", "step_limit", "question"]
    id: str | None = None


class InconsistencyResult(_Frame):
    """``refused``: the fragment is not in the base any more; ``failed``: a technical failure."""

    type: Literal["inconsistency_result"] = "inconsistency_result"
    fragment_id: str
    outcome: Literal["withdrawn", "kept", "refused", "failed"]
    text: str = ""


class SessionClosed(_Frame):
    """The last message of a session. ``error`` means a technical failure, whatever the
    termination is. It is a hint for a developer: the page neither shows nor compares it."""

    type: Literal["session_closed"] = "session_closed"
    termination: Termination
    error: str | None = None


class Pong(_Frame):
    type: Literal["pong"] = "pong"


ErrorReason = Literal[
    "malformed_json",  # not JSON, or JSON that is not an object
    "invalid_message",  # known type, but the fields do not match the protocol
    "unknown_type",
    "binary_frame",  # only text (JSON) frames are accepted
    "session_not_started",
    "session_already_started",
    "session_ending",  # EndSession was sent, or the session is closed
    "unknown_material",  # an upload id that does not exist (any more)
    "unknown_goal",  # a continued session of a subject or goal that is not remembered
    "not_open",  # the question was answered already, or never asked
    "wrong_mode",  # Question outside of MUT
    "source_not_shown",  # a report of a fragment the student was not shown
]


class Error(_Frame):
    """A message of the page was not accepted; the session goes on."""

    type: Literal["error"] = "error"
    reason: ErrorReason
    detail: str = ""
    id: str | None = None  # the question or fragment the rejected message was about


ServerMessage = Annotated[
    SessionStarted
    | SourceProgress
    | ModeQuery
    | InterviewQuestion
    | LearningStepShown
    | ControlQuestion
    | Feedback
    | AnswerShown
    | QuestionFailed
    | Gap
    | InconsistencyResult
    | SessionClosed
    | Pong
    | Error,
    Field(discriminator="type"),
]
