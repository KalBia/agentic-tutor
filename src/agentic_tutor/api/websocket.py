"""``WS /api/ws/session`` — the student's connection to the tutor (skeleton).

One connection holds one :class:`SessionConnection`. Week 2 attaches the agent
runtime to it; for now the connection only tracks the protocol state and
acknowledges messages.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import TypeAdapter, ValidationError

from agentic_tutor.api.messages import (
    Ack,
    AckPayload,
    ClientMessage,
    Error,
    ErrorPayload,
    ErrorReason,
    Message,
    Ping,
    Pong,
    ServerMessage,
    StartSession,
    System,
    SystemPayload,
)
from agentic_tutor.ontology import new_id

router = APIRouter()

CLIENT_MESSAGE_TYPES = frozenset({"start_session", "message", "ping"})
_client_message = TypeAdapter[ClientMessage](ClientMessage)  # type: ignore[valid-type]


class SessionConnection:
    """Per-connection session state: protocol bookkeeping only until Week 2."""

    def __init__(self) -> None:
        self.session_id: str | None = None
        self.received = 0  # number of acknowledged student messages

    @property
    def started(self) -> bool:
        return self.session_id is not None

    def handle(self, raw: str) -> ServerMessage:
        """Parses one text frame and returns the reply (never raises on bad input)."""
        try:
            data = json.loads(raw)
        except ValueError as exc:
            return _error("malformed_json", f"invalid JSON: {exc.msg}")
        if not isinstance(data, dict):
            return _error("malformed_json", "the message must be a JSON object")
        try:
            message = _client_message.validate_python(data)
        except ValidationError as exc:
            if "type" in data and data["type"] not in CLIENT_MESSAGE_TYPES:
                return _error("unknown_type", f"unknown message type: {data['type']!r}")
            return _error("invalid_message", _format(exc))
        return self._dispatch(message)

    def _dispatch(self, message: ClientMessage) -> ServerMessage:
        if isinstance(message, Ping):
            return Pong()
        if isinstance(message, StartSession):
            if self.started:
                return _error("session_already_started", f"session {self.session_id} is running")
            self.session_id = new_id("sesja")
            return System(payload=SystemPayload(event="session_started", session_id=self.session_id))
        assert isinstance(message, Message)
        if not self.started:
            return _error("session_not_started", 'send {"type": "start_session"} first')
        self.received += 1
        return Ack(payload=AckPayload(seq=self.received, echo=message.payload.text))


CLIENT_MESSAGE_TYPES = frozenset({"start_session", "message", "ping"})


def _error(reason: ErrorReason, detail: str) -> Error:
    return Error(payload=ErrorPayload(reason=reason, detail=detail))


def _format(exc: ValidationError) -> str:
    locs = [".".join(str(part) for part in error["loc"]) or "<root>" for error in exc.errors()]
    return f"invalid message: {'; '.join(locs)}"


@router.websocket("/session")
async def session_socket(websocket: WebSocket) -> None:
    await websocket.accept()
    connection = SessionConnection()
    try:
        while True:
            frame = await websocket.receive()
            if frame["type"] == "websocket.disconnect":
                break
            if frame["type"] != "websocket.receive":
                continue
            if "text" not in frame:
                reply: ServerMessage = _error("binary_frame", "send JSON as a text frame")
            else:
                reply = connection.handle(frame["text"])
            await websocket.send_text(reply.model_dump_json())
    except WebSocketDisconnect:
        pass
