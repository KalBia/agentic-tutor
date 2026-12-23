"""``WS /api/ws/session``: one connection is one session of one student."""

from __future__ import annotations

import asyncio
import json
import logging
from urllib.parse import urlsplit

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import TypeAdapter, ValidationError

from agentic_tutor.api import protocol as p
from agentic_tutor.api.sessions import Emit, WebSession, WebSessions
from agentic_tutor.api.student import RejectedError
from agentic_tutor.llm import describe
from agentic_tutor.ontology import Termination

logger = logging.getLogger(__name__)

router = APIRouter()

_client_message: TypeAdapter[p.ClientMessage] = TypeAdapter(p.ClientMessage)


class Connection:
    """What the frames of one connection mean. Replies and the words of the agents all go
    through ``emit``, in order."""

    def __init__(self, sessions: WebSessions, emit: Emit) -> None:
        self.sessions = sessions
        self.emit = emit
        self.session: WebSession | None = None

    def receive(self, raw: str) -> None:
        """Handle one text frame; bad input is answered with ``error`` and changes nothing."""
        try:
            self._dispatch(_parse(raw))
        except RejectedError as rejected:
            self.emit(rejected.error)

    def leave(self) -> None:
        """The student is gone, so nobody would answer the agents any more."""
        if self.session is not None:
            self.session.student.end()

    def _dispatch(self, message: p.ClientMessage) -> None:
        if isinstance(message, p.Ping):
            self.emit(p.Pong())
            return
        if isinstance(message, p.StartSession):
            if self.session is not None:
                raise RejectedError("session_already_started", "one session per connection")
            self._start(message)
            return
        if self.session is None:
            raise RejectedError("session_not_started", "send start_session first")
        student = self.session.student
        match message:
            case p.ChooseMode():
                student.choose_mode(message.id, message.mode)
            case p.Answer():
                student.answer(message.id, message.text)
            case p.Question():
                student.ask_question(message.id, message.text)
            case p.ReportInconsistency():
                student.report(message.fragment_id, message.description)
            case p.EndSession():
                student.end()


    def _start(self, message: p.StartSession) -> None:
        try:
            self.session = self.sessions.start(message, self.emit)
        except RejectedError:
            raise
        except Exception as error:  # noqa: BLE001 - e.g. a wrong model address or an unwritable file
            logger.error("A session could not be started: %s", describe(error))
            self.emit(p.SessionClosed(termination=Termination.NEUTRAL, error=type(error).__name__))


def _parse(raw: str) -> p.ClientMessage:
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as error:
        raise RejectedError("malformed_json", str(error)) from None
    if not isinstance(data, dict):
        raise RejectedError("malformed_json", "a message is a JSON object")
    try:
        return _client_message.validate_python(data)
    except ValidationError as error:
        if str(data.get("type")) not in p.CLIENT_MESSAGE_TYPES:
            raise RejectedError("unknown_type", f"unknown message type: {data.get('type')!r}") from None
        fields = [".".join(map(str, e["loc"][1:])) for e in error.errors()]
        raise RejectedError("invalid_message", f"wrong fields: {', '.join(fields)}") from None


def same_origin(websocket: WebSocket) -> bool:
    """Browsers let any page open a WebSocket to localhost, so a strange page could start
    sessions here. They always send Origin; other programs need not."""
    origin = websocket.headers.get("origin")
    return origin is None or urlsplit(origin).netloc == websocket.headers.get("host")


@router.websocket("/session")
async def session_socket(websocket: WebSocket) -> None:
    if not same_origin(websocket):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    outgoing: asyncio.Queue[p.ServerMessage] = asyncio.Queue()
    connection = Connection(websocket.app.state.sessions, outgoing.put_nowait)
    writer = asyncio.create_task(_write(websocket, outgoing))
    try:
        while (frame := await websocket.receive())["type"] != "websocket.disconnect":
            if frame.get("text") is None:
                outgoing.put_nowait(p.Error(reason="binary_frame", detail="send JSON as a text frame"))
            else:
                connection.receive(frame["text"])
    except WebSocketDisconnect:
        pass
    except Exception as error:
        # Without the text of the frame: it is what the student wrote.
        logger.error("The connection of a session failed: %s", describe(error))
        raise
    finally:
        connection.leave()
        writer.cancel()
        await asyncio.gather(writer, return_exceptions=True)


async def _write(websocket: WebSocket, outgoing: asyncio.Queue[p.ServerMessage]) -> None:
    while True:
        message = await outgoing.get()
        await websocket.send_text(message.model_dump_json())
