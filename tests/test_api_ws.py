"""WebSocket session protocol: handshake, happy path, errors that leave the socket open."""

import pytest
from fastapi.testclient import TestClient

from agentic_tutor.api.app import create_app

START = '{"type": "start_session", "payload": {"goal": "residua zespolone", "materials": ["wyklad.md"]}}'
MESSAGE = '{"type": "message", "payload": {"text": "Czym są residua?"}}'


@pytest.fixture
def client():
    return TestClient(create_app())


def _open(client) -> "TestClient.websocket_connect":
    return client.websocket_connect("/api/ws/session")


def test_handshake_and_happy_path(client):
    with _open(client) as ws:
        ws.send_text(START)
        started = ws.receive_json()
        assert started["type"] == "system"
        assert started["payload"]["event"] == "session_started"
        session_id = started["payload"]["session_id"]

        ws.send_text(MESSAGE)
        assert ws.receive_json() == {"type": "ack", "payload": {"seq": 1, "echo": "Czym są residua?"}}

        ws.send_text(MESSAGE)
        assert ws.receive_json()["payload"]["seq"] == 2

        ws.send_text('{"type": "ping"}')
        assert ws.receive_json() == {"type": "pong", "payload": {}}

        # a second connection gets its own session state
    with _open(client) as other:
        other.send_text(START)
        assert other.receive_json()["payload"]["session_id"] != session_id


def test_ping_works_before_the_session_starts(client):
    with _open(client) as ws:
        ws.send_text('{"type": "ping", "payload": {}}')
        assert ws.receive_json()["type"] == "pong"


def test_message_before_start_is_an_error(client):
    with _open(client) as ws:
        ws.send_text(MESSAGE)
        assert ws.receive_json() == {
            "type": "error",
            "payload": {"reason": "session_not_started", "detail": 'send {"type": "start_session"} first'},
        }
        ws.send_text(START)
        assert ws.receive_json()["type"] == "system"
        ws.send_text(START)
        assert ws.receive_json()["payload"]["reason"] == "session_already_started"


@pytest.mark.parametrize(
    ("frame", "reason"),
    [
        ('{"type": "not_a_type", "payload": {}}', "unknown_type"),
        ("{not json", "malformed_json"),
        ("[1, 2, 3]", "malformed_json"),
        ('{"type": "message", "payload": {"text": "   "}}', "invalid_message"),
        ('{"payload": {"text": "x"}}', "invalid_message"),
    ],
)
def test_bad_frames_answer_with_error_and_keep_the_socket_open(client, frame, reason):
    with _open(client) as ws:
        for _ in range(2):  # repeated errors do not close the connection either
            ws.send_text(frame)
            reply = ws.receive_json()
            assert reply["type"] == "error"
            assert reply["payload"]["reason"] == reason
            assert reply["payload"]["detail"]
        ws.send_text(START)
        assert ws.receive_json()["type"] == "system"
        ws.send_text(MESSAGE)
        assert ws.receive_json()["type"] == "ack"


def test_binary_frame_is_rejected_and_socket_stays_open(client):
    with _open(client) as ws:
        ws.send_bytes(b"\x00\x01")
        assert ws.receive_json()["payload"]["reason"] == "binary_frame"
        ws.send_text('{"type": "ping"}')
        assert ws.receive_json()["type"] == "pong"
