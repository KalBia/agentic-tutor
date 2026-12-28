"""The sessions of one server: subjects and their knowledge bases, uploads, running agents.

Everything here runs on the event loop, reads of the knowledge bases too: sessions of a
subject share one connection, and its reads take no lock.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import unicodedata
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path

from agentic_tutor.acl import GaiaProtocol, Performative
from agentic_tutor.agents.session_actor import MODEL_RETRY_PAUSES
from agentic_tutor.api import protocol as p
from agentic_tutor.api.student import RejectedError, StudentActor
from agentic_tutor.config import Settings
from agentic_tutor.llm import LLM
from agentic_tutor.ontology import Material, StepDecision, Termination, VerdictKind, new_id
from agentic_tutor.orchestrator import ActorSystem, MessageRecord, RestartPolicy
from agentic_tutor.runtime import SessionAgents, build_session_agents, spawn_session
from agentic_tutor.storage.knowledge_base import (
    KnowledgeBase,
    RememberedGoal,
    SourceSummary,
    knowledge_base_path,
)
from agentic_tutor.storage.sessions import SessionStore
from agentic_tutor.tools.search import MaterialSearch

logger = logging.getLogger(__name__)

Emit = Callable[[p.ServerMessage], None]

MAX_UPLOADS = 200
"""Files kept in memory for sessions that have not started yet; the oldest is dropped."""


class Uploads:
    """Parsed course files between ``POST /api/materials`` and the start of a session."""

    def __init__(self, limit: int = MAX_UPLOADS) -> None:
        self._limit = limit
        self._lock = threading.Lock()  # files are parsed in the thread pool of the server
        self._files: OrderedDict[str, list[Material]] = OrderedDict()

    def add(self, materials: list[Material]) -> str:
        upload_id = new_id("plik")
        with self._lock:
            self._files[upload_id] = materials
            while len(self._files) > self._limit:
                self._files.popitem(last=False)
        return upload_id

    def get(self, upload_ids: list[str]) -> list[Material]:
        """They stay here: a session that failed may be started again with the same files."""
        with self._lock:
            files = {upload_id: self._files.get(upload_id) for upload_id in upload_ids}
        missing = next((upload_id for upload_id, file in files.items() if file is None), None)
        if missing is not None:
            raise RejectedError("unknown_material", "upload the file again", about=missing)
        return [material for file in files.values() for material in file or []]


def same_subject(name: str) -> str:
    """Equal for names a person takes for the same. The file of the knowledge base cannot tell:
    "C", "C++" and "C#" share one."""
    return " ".join(unicodedata.normalize("NFC", name).casefold().split())


class Library:
    """The knowledge bases of all subjects, each opened once."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self._open: dict[Path, KnowledgeBase] = {}
        self._names: dict[str, str] = {}  # also of subjects whose first session is running

    def subjects(self) -> list[tuple[str, list[RememberedGoal]]]:
        """Subjects with accepted fragments and their goals."""
        found = [(name, self._at(self._path(name)).goals(name)) for name in self._stored()]
        return [(name, goals) for name, goals in found if goals and self.has_materials(name)]

    def find(self, subject: str) -> tuple[str, KnowledgeBase] | None:
        """The name under which the subject is stored, and its knowledge base."""
        same = [name for name in self._stored() if same_subject(name) == same_subject(subject)]
        # The command line may have stored two spellings; each has its own goals and materials.
        name = subject if subject in same else next(iter(same), None)
        return (name, self._at(self._path(name))) if name is not None else None

    def find_or_create(self, subject: str) -> tuple[str, KnowledgeBase]:
        if (found := self.find(subject)) is not None:
            return found
        clean = " ".join(unicodedata.normalize("NFC", subject).split())
        name = self._names.setdefault(same_subject(subject), clean)
        return name, self._at(self._path(name))

    def sources(self, subject: str) -> list[SourceSummary] | None:
        found = self.find(subject)
        return found[1].sources(found[0]) if found else None

    def _stored(self) -> list[str]:
        # A leading underscore: the file of session states, see open_session_store().
        paths = [path for path in sorted(self.data_dir.glob("*.sqlite")) if path.name[0] != "_"]
        names = []
        for path in paths:
            try:
                names += self._at(path).subjects()
            except sqlite3.Error as error:  # one broken file must not hide the other subjects
                logger.warning("%s cannot be read: %s", path.name, type(error).__name__)
        return names

    def has_materials(self, subject: str) -> bool:
        return any(source.withdrawn != "all" for source in self._at(self._path(subject)).sources(subject))

    def _path(self, subject: str) -> Path:
        return knowledge_base_path(self.data_dir, subject)

    def _at(self, path: Path) -> KnowledgeBase:
        if path not in self._open:
            self._open[path] = KnowledgeBase(path)
        return self._open[path]


class WebSession:
    """One running session. ``student`` is the way to act in it."""

    def __init__(self, agents: SessionAgents, goal: str, emit: Emit) -> None:
        self.agents = agents
        self.goal = goal
        self._emit = emit
        self._checked: dict[str, str] = {}  # reply_with of a request to the Reviewer -> source
        self._closed = False
        self._mastered = self._skipped = False
        self.student: StudentActor

    def say(self, message: p.ServerMessage) -> None:
        """To the page; what concerns the goal is remembered on the way. Nothing follows
        ``session_closed``, although the Reviewer may still be busy with a material or a report."""
        if self._closed:
            return
        if isinstance(message, p.ModeQuery):  # its materials are ready
            self._record_goal(achieved=False)
        elif isinstance(message, p.Feedback):
            self._mastered |= message.decision is StepDecision.MASTERED
        elif isinstance(message, p.Gap):
            self._skipped = True
        elif isinstance(message, p.SessionClosed):
            self._closed = True
            # Sukces also ends a plan in which every topic was given up; the student should come
            # back to such a goal.
            if message.termination is Termination.SUCCESS and (self._mastered or not self._skipped):
                self._record_goal(achieved=True)
        self._emit(message)

    def _record_goal(self, *, achieved: bool) -> None:
        try:
            self.agents.kb.record_goal(self.agents.subject, self.goal, achieved=achieved)
        except sqlite3.Error as error:  # the session is worth more than its entry on a list
            logger.warning("The goal could not be recorded: %s", type(error).__name__)

    def ended(self, *, failure: str | None) -> None:
        """All agents are stopped. Without ZamknięcieSesji the page would wait for ever."""
        self.say(p.SessionClosed(termination=Termination.NEUTRAL, error=failure or "stopped"))

    def watch(self, record: MessageRecord) -> None:
        """Shows the name of every material on its way to the Reviewer, never the content or
        the reason of a verdict."""
        msg, researcher = record.message, self.agents.researcher.name
        if msg.sender == researcher and msg.gaia_protocol is GaiaProtocol.PRZEKAZANIE_MATERIALOW:
            source = msg.content["material"]["source"]
            if record.delivered:
                self._checked[str(msg.reply_with)] = source
            self.say(p.SourceProgress(source=source, status="checking" if record.delivered else "failed"))
        elif msg.receiver == researcher and msg.performative is not Performative.AGREE:
            source = self._checked.pop(str(msg.in_reply_to), None)
            if source is not None:
                self.say(p.SourceProgress(source=source, status=_status(msg.performative, msg.content)))


def _status(performative: Performative, content: dict) -> str:
    if performative is Performative.FAILURE:
        return "failed"
    if performative is Performative.REFUSE:  # withdrawn earlier
        return "rejected"
    accepted = content["verdict"]["kind"] == VerdictKind.ACCEPTED.value
    return "accepted" if accepted else "rejected"  # a corrected version is checked again


class WebSessions:
    """Starts sessions on one :class:`ActorSystem` and cleans up after them."""

    def __init__(
        self,
        system: ActorSystem,
        settings: Settings,
        uploads: Uploads,
        *,
        llm: LLM | None = None,
        search: MaterialSearch | None = None,
        pauses: tuple[float, ...] = MODEL_RETRY_PAUSES,
    ) -> None:
        self.system = system
        self.settings = settings
        self.uploads = uploads
        self.library = Library(settings.data_dir)
        self._llm = llm
        self._search = search
        self._pauses = pauses
        self._store = SessionStore()  # a session does not outlive this process
        self._running: set[asyncio.Task[None]] = set()

    def start(self, request: p.StartSession, emit: Emit) -> WebSession:
        """Raises :class:`RejectedError` when the request names something that does not exist."""
        materials = self.uploads.get(request.materials)
        if request.new:
            subject, kb = self.library.find_or_create(request.subject)
        else:
            subject, kb = self._continued(request)
        session_id = new_id("sesja")
        agents = build_session_agents(
            session_id,
            subject,
            settings=self.settings,
            kb=kb,
            llm=self._llm,
            search=self._search,
        )
        session = WebSession(agents, request.goal, emit)
        running = spawn_session(
            self.system, agents, self._store, goal=request.goal, pauses=self._pauses
        )
        session.say(p.SessionStarted(session_id=session_id))
        unsubscribe = self.system.router.subscribe(session.watch)
        student = running.node.spawn(
            agents.student_name,
            StudentActor,
            policy=RestartPolicy(max_restarts=0),
            session_id=session_id,
            supervisor=agents.supervisor.name,
            tutor=agents.tutor.name,
            reviewer=agents.reviewer.name,
            new=request.new,
            goal=request.goal,
            materials=materials,
            emit=session.say,
        )
        assert isinstance(student, StudentActor)
        session.student = student

        async def finish() -> None:
            try:
                await running.wait()
            finally:
                unsubscribe()
                student.ending = True  # after a crash there is nobody to send ZakończenieSesji to
                failure = running.node.failure
                session.ended(failure=type(failure.error).__name__ if failure else None)
                self._store.discard(session_id)
                # A verdict that comes later still leaves a record, but a small one.
                self.system.router.forget(set(running.node.actor_names()))

        task = asyncio.create_task(finish(), name=f"finish:{session_id}")
        self._running.add(task)
        task.add_done_callback(self._running.discard)
        return session

    def _continued(self, request: p.StartSession) -> tuple[str, KnowledgeBase]:
        found = self.library.find(request.subject)
        goals = {g.goal for g in found[1].goals(found[0])} if found else set()
        if found is None or request.goal not in goals or not self.library.has_materials(found[0]):
            raise RejectedError("unknown_goal", "no such goal in this subject")
        return found

    async def close(self) -> None:
        """After the system has stopped: let the last sessions clean up."""
        await asyncio.gather(*self._running, return_exceptions=True)
