"""Sessions behind the WebSocket: whole sessions on the real agents with a fake model."""

from __future__ import annotations

import asyncio
import json
import threading
from contextlib import asynccontextmanager

import pytest
from conftest import SUBJECT, FakeLLM
from fastapi.testclient import TestClient
from orchestrator_support import assert_no_leaked_tasks, wait_until
from starlette.websockets import WebSocketDisconnect

from agentic_tutor.agents.reviewer import ReviewAssessment
from agentic_tutor.api.app import create_app
from agentic_tutor.api.sessions import Uploads, WebSessions
from agentic_tutor.api.websocket import Connection
from agentic_tutor.ontology import Fragment, Material, SourceType
from agentic_tutor.orchestrator import ActorSystem
from agentic_tutor.storage.knowledge_base import KnowledgeBaseWriter
from agentic_tutor.tools.web_search import SearchError

GOAL = "twierdzenie o residuach"


class Search:
    """Finds one page about anything but the topics of ``missing``."""

    def __init__(self, *missing):
        self.missing = missing

    def search(self, subject, query, *, limit=5):
        if any(topic in query for topic in self.missing):
            return []
        url = f"https://x.pl/{query}"
        return [Material(title=query, source=url, content=f"O: {query}", source_type=SourceType.EXTERNAL)]


class Page:
    """The other end of a connection, without a network."""

    def __init__(self, sessions):
        self.seen, self.read = [], 0
        self.connection = Connection(sessions, lambda m: self.seen.append(json.loads(m.model_dump_json())))

    def send(self, type_, **fields):
        self.connection.receive(json.dumps({"type": type_, **fields}))

    def start(self, subject=SUBJECT, goal=GOAL, **fields):
        self.send("start_session", subject=subject, goal=goal, **fields)

    async def until(self, *types):
        """The next message of one of these types; earlier ones are skipped."""
        while True:
            await wait_until(lambda: len(self.seen) > self.read, timeout=4)
            message = self.seen[self.read]
            self.read += 1
            if message["type"] in types:
                return message

    def types(self):
        return [m["type"] for m in self.seen]

    async def choose(self, mode):
        self.send("choose_mode", id=(await self.until("mode_query"))["id"], mode=mode)

    async def learn(self, answer="dobrze"):
        """Answer everything until the session is closed."""
        while (m := await self.until("interview_question", "control_question", "session_closed"))["type"] != "session_closed":
            self.send("answer", id=m["id"], text=answer)
        return m


class Server:
    def __init__(self, system, settings, llm, search):
        self.system, self.settings, self.uploads = system, settings, Uploads()
        self.sessions = WebSessions(system, settings, self.uploads, llm=llm, search=search, pauses=(0, 0))

    def page(self):
        return Page(self.sessions)

    def goals(self):
        return {name: [(g.goal, g.achieved) for g in goals] for name, goals in self.sessions.library.subjects()}

    def names(self):
        """Agents of sessions; the Reviewers stay."""
        return [n for n in self.system.router.names if not n.startswith("Reviewer")]


def with_material(library):
    _, kb = library.find_or_create(SUBJECT)
    kb.record_goal(SUBJECT, GOAL)
    fragment = Fragment(subject=SUBJECT, content="x", source="w.md#1", source_type=SourceType.COURSE)
    return KnowledgeBaseWriter(kb), KnowledgeBaseWriter(kb).add_fragment(fragment)


@pytest.fixture
def server(settings):
    @asynccontextmanager
    async def start(llm=None, search=None):
        async with ActorSystem() as system:
            s = Server(system, settings, llm or FakeLLM(), search or Search())
            yield s
        await s.sessions.close()
        await assert_no_leaked_tasks()

    return start


# -- whole sessions -----------------------------------------------------------


@pytest.mark.asyncio
async def test_learning_session_from_a_file_to_success(server):
    async with server() as s:
        page = s.page()
        file = Material(title="w", content="Residuum", source="wykład.md#1", source_type=SourceType.COURSE)
        page.start(materials=[s.uploads.add([file])])
        await page.choose("TUT")
        assert (await page.learn()) == {"type": "session_closed", "termination": "sukces", "error": None}
        assert page.types()[0] == "session_started"
        progress = [(m["source"], m["status"]) for m in page.seen if m["type"] == "source_progress"]
        assert progress[:2] == [("wykład.md#1", "checking"), ("wykład.md#1", "accepted")]
        steps = [m for m in page.seen if m["type"] == "learning_step"]
        assert len(steps) == 2 and all(m["sources"][0]["id"].startswith("frag-") for m in steps)
        assert s.goals() == {SUBJECT: [(GOAL, True)]}


@pytest.mark.asyncio
async def test_question_session_with_an_answer_and_a_gap(server):
    async with server(search=Search("mundial")) as s:
        page = s.page()
        page.start()
        await page.choose("MUT")
        page.send("question", id="q1", text="Co to jest residuum?")
        assert (await page.until("answer", "gap"))["type"] == "answer"
        page.send("question", id="q2", text="mundial?")
        gap = await page.until("answer", "gap")
        assert (gap["id"], gap["cause"]) == ("q2", "question")
        page.send("end_session")
        assert (await page.until("session_closed"))["termination"] == "neutralne"
        assert s.goals() == {SUBJECT: [(GOAL, False)]}


@pytest.mark.asyncio
async def test_goal_without_materials_is_a_gap_and_is_not_offered_later(server):
    async with server(search=Search("residuach")) as s:
        page = s.page()
        page.start()
        closed = await page.until("session_closed")
        assert (closed["termination"], closed["error"]) == ("porażka", None)
        assert [m["cause"] for m in page.seen if m["type"] == "gap"] == ["goal"]
        assert s.goals() == {}


@pytest.mark.asyncio
async def test_search_that_does_not_work_is_a_technical_error_and_not_a_gap(server):
    class Broken:
        def search(self, subject, query, *, limit=5):
            raise SearchError("quota")

    async with server(search=Broken()) as s:
        page = s.page()
        page.start()
        closed = await page.until("session_closed")
        assert (closed["termination"], closed["error"]) == ("porażka", "SearchError")
        assert "gap" not in page.types()


@pytest.mark.asyncio
async def test_model_that_does_not_work_is_a_technical_error_and_not_a_gap(server):
    def fail(user):
        raise ConnectionError

    async with server(llm=FakeLLM({"ReviewAssessment": fail})) as s:
        page = s.page()
        page.start()
        closed = await page.until("session_closed")
        assert (closed["termination"], closed["error"]) == ("porażka", "ConnectionError")
        assert "gap" not in page.types()
        assert [m["status"] for m in page.seen if m["type"] == "source_progress"][-1] == "failed"


@pytest.mark.asyncio
async def test_progress_does_not_reveal_what_is_in_a_material(server):
    async with server() as s:
        page = s.page()
        page.start()
        await page.until("mode_query")
        (first, *_) = [m for m in page.seen if m["type"] == "source_progress"]
        assert set(first) == {"type", "source", "status"}


# -- subjects and goals -------------------------------------------------------


@pytest.mark.asyncio
async def test_earlier_goal_is_learned_again_without_looking_for_materials(server):
    async with server() as s:
        for goal in (GOAL, "szereg Laurenta"):
            page = s.page()
            page.start(goal=goal)
            await page.choose("MUT")
            page.send("end_session")
            await page.until("session_closed")
        assert [goal for goal, _ in s.goals()[SUBJECT]] == ["szereg Laurenta", GOAL]
        page = s.page()
        page.start("  analiza  ZESPOLONA ", GOAL, new=False)
        await page.choose("TUT")
        llm_goals = s.sessions._llm.calls
        assert (await page.learn())["termination"] == "sukces"
        assert "source_progress" not in page.types()[: page.types().index("mode_query")]
        assert GOAL in [user for name, user in llm_goals if name == "InterviewPlan"][-1]
        assert s.goals() == {SUBJECT: [(GOAL, True), ("szereg Laurenta", False)]}


@pytest.mark.asyncio
async def test_goal_in_which_nothing_was_mastered_is_still_to_be_finished(server):
    async with server() as s:
        page = s.page()
        page.start()
        await page.choose("TUT")
        assert (await page.learn(answer="nie wiem"))["termination"] == "sukces"
        assert {m["cause"] for m in page.seen if m["type"] == "gap"} == {"step_limit"}
        assert s.goals() == {SUBJECT: [(GOAL, False)]}


@pytest.mark.asyncio
async def test_goal_cannot_be_continued_without_materials(server):
    async with server() as s:
        writer, fragment = with_material(s.sessions.library)
        writer.withdraw(fragment.id)
        page = s.page()
        page.start(new=False)
        assert (await page.until("error", "session_started"))["reason"] == "unknown_goal"


@pytest.mark.parametrize("subject, goal", [("Nieznany", GOAL), (SUBJECT, "inny cel")])
@pytest.mark.asyncio
async def test_unknown_subject_or_goal_cannot_be_continued(server, subject, goal):
    async with server() as s:
        with_material(s.sessions.library)
        page = s.page()
        page.start(subject, goal, new=False)
        assert (await page.until("error"))["reason"] == "unknown_goal"
        page.start()  # the connection can still be used
        await page.until("session_started")
        assert s.sessions.library.find("Nieznany") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("first, second", [("C", "C++"), ("Analiza zespolona", "Analiza_zespolona")])
async def test_subjects_that_share_a_file_are_not_mixed_up(server, first, second):
    async with server() as s:
        for subject in (first, second):
            page = s.page()
            page.start(subject, f"wskaźniki w {subject}")
            await page.until("mode_query")
            page.connection.leave()
            await page.until("session_closed")
        assert s.goals() == {name: [(f"wskaźniki w {name}", False)] for name in (first, second)}
        (source,) = s.sessions.library.sources(second.lower())
        assert source.source == f"https://x.pl/wskaźniki w {second}"


@pytest.mark.asyncio
async def test_goal_is_not_offered_when_the_student_leaves_before_all_materials_are_verified(server):
    leave = threading.Event()

    def slow(user):  # the page found on the web is still being verified when the student leaves
        leave.wait(5)
        return ReviewAssessment(explains=True, verdict="zaakceptowany", justification="")

    async with server(llm=FakeLLM({"ReviewAssessment": slow})) as s:
        page = s.page()
        file = Material(title="w", content="Residuum", source="w.md", source_type=SourceType.COURSE)
        page.start(materials=[s.uploads.add([file])])
        while (await page.until("source_progress"))["status"] != "accepted":
            pass
        assert "mode_query" not in page.types() and s.goals() == {}
        page.connection.leave()
        await page.until("session_closed")
        leave.set()
        assert s.goals() == {}


@pytest.mark.asyncio
async def test_two_stored_spellings_of_a_subject_can_both_be_used(server):
    async with server() as s:
        for name in ("Analiza zespolona", "analiza zespolona"):
            kb = s.sessions.library.find_or_create(SUBJECT)[1]
            kb.record_goal(name, f"cel: {name}")
            fragment = Fragment(subject=name, content="x", source=f"{name}.md", source_type=SourceType.COURSE)
            KnowledgeBaseWriter(kb).add_fragment(fragment)
        for name in ("Analiza zespolona", "analiza zespolona"):
            page = s.page()
            page.start(name, f"cel: {name}", new=False)
            assert (await page.until("mode_query", "error"))["type"] == "mode_query"
            assert [m.source for m in s.sessions.library.sources(name)] == [f"{name}.md"]


@pytest.mark.asyncio
async def test_two_sessions_of_one_new_subject_share_the_base_and_the_reviewer(server):
    async with server() as s:
        pages = [s.page(), s.page()]
        pages[0].start("Topologia", "zwartość")
        pages[1].start("topologia", "spójność")
        for page, own in zip(pages, ("zwartość", "spójność"), strict=True):
            await page.choose("TUT")
            assert {m["source"] for m in page.seen if "source" in m} == {f"https://x.pl/{own}"}
        assert [(await page.learn())["termination"] for page in pages] == ["sukces", "sukces"]
        assert list(s.goals()) == ["Topologia"]
        assert [n for n in s.system.router.names if n.startswith("Reviewer")] == ["Reviewer-Topologia"]


# -- ends -----------------------------------------------------------------------


@pytest.mark.parametrize("phase", ["start", "source_progress", "mode_query", "interview_question", "control_question"])
@pytest.mark.asyncio
async def test_student_who_disconnects_leaves_nothing_behind(server, phase):
    async with server() as s:
        page = s.page()
        page.start()
        if phase in ("interview_question", "control_question"):
            await page.choose("TUT")
        if phase == "control_question":
            for _ in range(2):
                page.send("answer", id=(await page.until("interview_question"))["id"], text=None)
        if phase != "start":
            await page.until(phase)
        page.connection.leave()
        await wait_until(lambda: not s.names())
        await wait_until(lambda: not s.sessions._running)
        assert page.types().count("session_closed") == 1 and page.types()[-1] == "session_closed"
        about_students = [r for r in s.system.message_log if "AgentStudenta" in r.message.sender + r.message.receiver]
        assert about_students == [] and s.system.router._observers == []


@pytest.mark.asyncio
async def test_crash_of_a_session_reaches_the_page(server):
    async with server() as s:
        page = s.page()
        page.start()
        await page.until("mode_query")
        student = page.connection.session.student
        student.on_wybor_trybu = None  # handled by a method that is broken
        student.handle = lambda msg: 1 / 0
        s.system.router.send(student._open.popitem()[1].model_copy(update={"reply_with": "x"}))
        closed = await page.until("session_closed")
        assert (closed["termination"], closed["error"]) == ("neutralne", "ZeroDivisionError")
        await wait_until(lambda: not s.sessions._running)
        letters = len(s.system.dead_letters)
        page.connection.leave()
        assert len(s.system.dead_letters) == letters


@pytest.mark.asyncio
async def test_session_that_cannot_be_started_is_closed_with_the_reason(server, monkeypatch):
    async with server() as s:
        monkeypatch.setattr("agentic_tutor.api.sessions.build_session_agents", lambda *a, **k: 1 / 0)
        page = s.page()
        page.start()
        assert (await page.until("session_closed"))["error"] == "ZeroDivisionError"


@pytest.mark.asyncio
async def test_server_can_stop_while_the_model_is_working(settings):
    started, release = threading.Event(), threading.Event()

    def slow(user):
        started.set()
        release.wait(2)

    async with ActorSystem(stop_timeout=0.05) as system:
        s = Server(system, settings, FakeLLM({"ReviewAssessment": slow}), Search())
        page = s.page()
        page.start()
        await asyncio.to_thread(started.wait, 2)
    release.set()
    await s.sessions.close()
    assert page.types()[-1] == "session_closed"


# -- uploads --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dropped_upload_is_an_error_and_the_newest_are_kept(server):
    uploads = Uploads(limit=2)
    first, second, third = (uploads.add([]) for _ in range(3))
    assert uploads.get([second, third]) == []
    async with server() as s:
        s.sessions.uploads = uploads
        page = s.page()
        page.start(materials=[third, first])
        error = await page.until("error")
        assert (error["reason"], error["id"]) == ("unknown_material", first)


# -- the network ----------------------------------------------------------------


@pytest.fixture
def client(settings, tmp_path):
    app = create_app(tmp_path / "dist", settings=settings, llm=FakeLLM(), search=Search(), pauses=(0, 0))
    with TestClient(app) as client:
        yield client


def connect(client, **headers):
    return client.websocket_connect("/api/ws/session", headers=headers)


def receive_until(ws, *types):
    for _ in range(50):
        if (message := ws.receive_json())["type"] in types:
            return message
    raise AssertionError(f"none of {types} came")


def test_uploaded_file_is_cited_under_its_own_name(client):
    files = [("files", (name, b"Residuum", "text/plain")) for name in ("a.txt", "Wykład 1.txt")]
    reports = client.post("/api/materials", files=files).json()["files"]
    with connect(client) as ws:
        ws.send_json({"type": "start_session", "subject": SUBJECT, "goal": GOAL, "materials": [reports[1]["id"]]})
        receive_until(ws, "mode_query")
    (web, file) = sorted(client.get("/api/materials", params={"subject": SUBJECT}).json(), key=lambda m: m["type"] == "kurs")
    assert (file["source"], file["type"], file["withdrawn"]) == ("Wykład 1.txt", "kurs", "none")
    assert (web["source"], web["type"]) == (f"https://x.pl/{GOAL}", "zewnętrzny")
    (subject,) = client.get("/api/subjects").json()
    assert (subject["subject"], subject["goals"][0]["goal"], subject["goals"][0]["achieved"]) == (SUBJECT, GOAL, False)
    assert subject["goals"][0]["last_used"].endswith("Z") and "T" in subject["goals"][0]["last_used"]


def test_same_file_sent_again_is_not_verified_twice(client):
    for position in (0, 1):
        files = [("files", ("w.txt", b"Residuum", "text/plain"))]
        files.insert(position, ("files", ("inny.txt", b"Biegun", "text/plain")))
        reports = {r["name"]: r["id"] for r in client.post("/api/materials", files=files).json()["files"]}
        with connect(client) as ws:
            ws.send_json({"type": "start_session", "subject": SUBJECT, "goal": GOAL, "materials": [reports["w.txt"]]})
            seen = []
            while (m := ws.receive_json())["type"] != "mode_query":
                seen.append(m)
        checked = [m["source"] for m in seen if m["type"] == "source_progress" and m["status"] == "checking"]
        assert ("w.txt#1" in checked) is (position == 0)


def test_lost_connection_ends_the_session(client):
    with connect(client) as ws:
        ws.send_json({"type": "start_session", "subject": SUBJECT, "goal": GOAL})
        receive_until(ws, "mode_query")
    client.portal.call(wait_until, lambda: not client.app.state.sessions._running)


def test_materials_of_an_unknown_subject(client):
    assert client.get("/api/materials", params={"subject": "Nieznany"}).status_code == 404
    assert client.get("/api/subjects").json() == []


@pytest.mark.parametrize(
    ("frame", "reason"),
    [
        ('{"type": "not_a_type"}', "unknown_type"),
        ('{"type": ["x"]}', "unknown_type"),
        ("{not json", "malformed_json"),
        ("[1, 2, 3]", "malformed_json"),
        ("[" * 100_000, "malformed_json"),
        ('{"type": "start_session", "subject": "  ", "goal": "x"}', "invalid_message"),
        ('{"type": "answer", "id": "x"}', "invalid_message"),
        ('{"type": "answer", "id": "x", "text": "y"}', "session_not_started"),
    ],
)
def test_bad_frame_is_answered_and_the_connection_stays_open(client, frame, reason):
    with connect(client) as ws:
        ws.send_text(frame)
        assert ws.receive_json()["reason"] == reason
        ws.send_text('{"type": "ping"}')
        assert ws.receive_json() == {"type": "pong"}


def test_binary_frame_and_second_start_are_errors(client):
    with connect(client) as ws:
        ws.send_bytes(b"\x00\x01")
        assert ws.receive_json()["reason"] == "binary_frame"
        for _ in range(2):
            ws.send_json({"type": "start_session", "subject": SUBJECT, "goal": GOAL})
        assert receive_until(ws, "error")["reason"] == "session_already_started"


def test_strange_page_cannot_open_a_session(client):
    with connect(client, origin="http://testserver") as ws:
        ws.send_text('{"type": "ping"}')
        assert ws.receive_json()["type"] == "pong"
    with pytest.raises(WebSocketDisconnect), connect(client, origin="https://evil.example"):
        pass


def test_other_files_of_the_directory_do_not_disturb_the_list(client, settings):
    with_material(client.app.state.sessions.library)
    (settings.data_dir / "zepsuty.sqlite").write_bytes(b"to nie jest baza" * 100)
    (settings.data_dir / "_sesje.sqlite").touch()  # belongs to open_session_store()
    assert [s["subject"] for s in client.get("/api/subjects").json()] == [SUBJECT]
    assert (settings.data_dir / "_sesje.sqlite").stat().st_size == 0


def test_subject_whose_materials_were_all_withdrawn_is_not_offered(client):
    writer, fragment = with_material(client.app.state.sessions.library)
    writer.withdraw(fragment.id)
    assert client.get("/api/subjects").json() == []
