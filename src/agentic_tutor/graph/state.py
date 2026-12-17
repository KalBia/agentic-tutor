"""LangGraph state of one learning session and the student-reply protocol."""

from __future__ import annotations

import operator
from typing import Annotated, Literal

from pydantic import BaseModel, Field
from typing_extensions import TypedDict

from agentic_tutor.acl import ACLMessage
from agentic_tutor.agents.supervisor import SessionState
from agentic_tutor.ontology import Gap, InterviewItem, LearningStep, Material, Termination


class SessionGraphState(TypedDict, total=False):
    # --- input (StartSesji) ---
    session_id: str
    subject: str
    is_new: bool

    # --- Supervisor only (Stan sesji) ---
    session: SessionState
    pending_termination: Termination

    # --- shared resources living in the session ---
    goal: str  # Cel nauki
    course_materials: list[Material]
    supplement_order: ACLMessage  # open ZlecenieUzupełnieniaBazy conversation

    # --- Diagnostyk ---
    interview: list[InterviewItem]
    interview_index: int

    # --- Tutor ---
    gaps: list[Gap]  # Lista luk
    current_step: LearningStep | None

    # --- messaging ---
    # Messages for the student not yet delivered; the next interrupt (or the
    # end of the run) hands them to AgentStudenta.
    outbox: list[ACLMessage]
    # Every ACL message exchanged in the session (for tracing / verification).
    transcript: Annotated[list[ACLMessage], operator.add]


class StudentReply(BaseModel):
    """Resume value sent back by AgentStudenta after an interrupt."""

    kind: Literal["text", "end"] = "text"
    text: str = ""
    goal: str | None = None
    materials: list[Material] = Field(default_factory=list)


class StudentPrompt(BaseModel):
    """Interrupt payload: what AgentStudenta must show and what it must answer."""

    messages: list[ACLMessage]  # informs delivered now
    query: ACLMessage | None  # query-ref the student answers, if any
    expects: Literal["materials", "mode", "answer", "question"]
