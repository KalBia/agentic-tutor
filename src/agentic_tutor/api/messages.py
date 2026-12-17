"""Message protocol of ``WS /api/ws/session``.

Every frame is a JSON object ``{"type": ..., "payload": {...}}``. The ``type``
field discriminates a pydantic union, so both sides validate with the same
models. Week 2 extends ``ServerMessage`` with the tutor's messages.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

# ---------------------------------------------------------------------------
# Client → server
# ---------------------------------------------------------------------------


class StartSession(BaseModel):
    """Begins a session on this connection (exactly once)."""

    type: Literal["start_session"] = "start_session"
    payload: StartSessionPayload


class StartSessionPayload(BaseModel):
    model_config = ConfigDict(extra="allow")  # Week 2 defines the full session parameters

    goal: str | None = None
    materials: list[str] = Field(default_factory=list)  # names of the uploaded course files


class Message(BaseModel):
    """A message from the student."""

    type: Literal["message"] = "message"
    payload: MessagePayload


class MessagePayload(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    text: str = Field(min_length=1)


class Ping(BaseModel):
    """Keep-alive; the server answers with ``pong``."""

    type: Literal["ping"] = "ping"
    payload: dict[str, object] = Field(default_factory=dict)


ClientMessage = Annotated[StartSession | Message | Ping, Field(discriminator="type")]


# ---------------------------------------------------------------------------
# Server → client
# ---------------------------------------------------------------------------


class System(BaseModel):
    """A lifecycle event of the session."""

    type: Literal["system"] = "system"
    payload: SystemPayload


class SystemPayload(BaseModel):
    model_config = ConfigDict(extra="allow")

    event: Literal["session_started"]
    session_id: str


class Ack(BaseModel):
    """Confirms that a ``message`` was received; ``echo`` repeats its text."""

    type: Literal["ack"] = "ack"
    payload: AckPayload


class AckPayload(BaseModel):
    seq: int  # 1-based number of the acknowledged message in this session
    echo: str


class Pong(BaseModel):
    type: Literal["pong"] = "pong"
    payload: dict[str, object] = Field(default_factory=dict)


# Why a frame was rejected; the socket stays open so the client can recover.
ErrorReason = Literal[
    "malformed_json",  # not JSON, or JSON that is not an object
    "invalid_message",  # JSON object whose payload does not match the protocol
    "unknown_type",  # "type" is not one of the client message types
    "binary_frame",  # only text (JSON) frames are accepted
    "session_not_started",  # "message" before "start_session"
    "session_already_started",  # a second "start_session" on the connection
]


class Error(BaseModel):
    type: Literal["error"] = "error"
    payload: ErrorPayload


class ErrorPayload(BaseModel):
    reason: ErrorReason
    detail: str = ""


ServerMessage = Annotated[System | Ack | Pong | Error, Field(discriminator="type")]
