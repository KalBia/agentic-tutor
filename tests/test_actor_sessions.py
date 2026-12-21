"""Whole sessions on the actor runtime: the real agents, a scripted student and a fake model."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest
from conftest import SUBJECT, FakeLLM
from orchestrator_support import assert_no_leaked_tasks, wait_until

from agentic_tutor.acl import ACLMessage, InteractionProtocol, Performative
from agentic_tutor.acl import GaiaProtocol as G
from agentic_tutor.agents.diagnostician import GapItem, GapList
from agentic_tutor.agents.supervisor_actor import SupervisorActor
from agentic_tutor.ontology import Fragment, Material, SourceType
from agentic_tutor.orchestrator import Actor, ActorSystem
from agentic_tutor.runtime import build_session_agents, spawn_session
from agentic_tutor.storage.knowledge_base import KnowledgeBaseWriter
from agentic_tutor.storage.sessions import SessionStore

pytestmark = pytest.mark.asyncio

P = Performative


class Student(Actor):
    """Opens the session and answers; asks ``questions`` in MUT; leaves at ``leave_at``."""

    def __init__(self, name, router, supervisor, tutor, *, new=True, mode="TUT", goal="twierdzenie o residuach",
                 questions=(), leave_at=None):
        super().__init__(name, router)
        self.supervisor, self.tutor = supervisor, tutor
        self.new, self.mode, self.goal = new, mode, goal
        self.questions, self.leave_at = list(questions), leave_at
        self.received = []

    async def startup(self):
        self.say(self.supervisor, G.START_SESJI, P.REQUEST, {"new_session": self.new})

    def say(self, receiver, gaia, performative, content=None):
        self.tell(receiver, ACLMessage(
            performative=performative, sender=self.name, receiver=receiver, gaia_protocol=gaia,
            protocol=InteractionProtocol.FIPA_REQUEST, conversation_id=f"{self.name}-{gaia.value}",
            content=content or {},
        ))  # fmt: skip

    def ask_or_leave(self):
        if self.questions:
            self.say(self.tutor, G.PYTANIE, P.QUERY_REF, {"question": self.questions.pop(0)})
        else:
            self.say(self.supervisor, G.ZAKONCZENIE_SESJI, P.CANCEL)

    async def handle(self, msg):
        self.received.append(msg)
        if msg.gaia_protocol is self.leave_at:
            self.say(self.supervisor, G.ZAKONCZENIE_SESJI, P.CANCEL)
        elif msg.performative is P.QUERY_REF:
            answers = {G.PROSBA_O_MATERIALY: {"goal": self.goal, "materials": []}, G.WYBOR_TRYBU: {"mode": self.mode}}
            self.tell(msg.sender, msg.reply(P.INFORM, answers.get(msg.gaia_protocol, {"answer": "dobrze"})))
            if msg.gaia_protocol is G.WYBOR_TRYBU and self.mode == "MUT":
                self.ask_or_leave()
        elif msg.gaia_protocol in (G.ODPOWIEDZ, G.KOMUNIKAT_LUKI) and self.mode == "MUT" and msg.in_reply_to:
            self.ask_or_leave()

    def got(self, gaia):
        return [m for m in self.received if m.gaia_protocol is gaia]


class Search:
    """Finds a material about anything but the topics of ``missing``."""

    def __init__(self, missing=()):
        self.missing = missing

    def search(self, subject, query, *, limit=5):
        if any(topic in query for topic in self.missing):
            return []
        return [
            Material(
                title=query,
                source=f"http://{query}",
                content=f"O temacie: {query}",
                source_type=SourceType.EXTERNAL,
            )
        ]


class Run:
    def __init__(self, system, kb, settings, search, store):
        self.system, self.kb, self.settings, self.search, self.store = system, kb, settings, search, store
        self.reviewer = None

    def start(self, session_id="s1", llm=None, **script):
        agents = build_session_agents(
            session_id, SUBJECT, settings=self.settings, kb=self.kb, llm=llm or FakeLLM(), search=self.search,
            reviewer=self.reviewer,
        )  # fmt: skip
        self.reviewer = agents.reviewer
        session = spawn_session(self.system, agents, self.store, pauses=(0, 0))
        session.student = session.node.spawn(
            agents.student_name, Student, agents.supervisor.name, agents.tutor.name, **script
        )
        session.agents = agents
        return session

    def messages(self, gaia, performative=None):
        return [r.message for r in self.system.message_log
                if r.message.gaia_protocol is gaia and performative in (None, r.message.performative)]


async def ended(session):
    return await asyncio.wait_for(session.wait(), 5)


@pytest.fixture
def run(kb, settings):
    @asynccontextmanager
    async def start(missing=(), dead_letters=False):
        async with ActorSystem() as system:
            yield Run(system, kb, settings, Search(missing), SessionStore())
            assert dead_letters or system.dead_letters == []
        await assert_no_leaked_tasks()

    return start


def gaps(*topics):
    return lambda user: GapList(gaps=[GapItem(topic=topic) for topic in topics])


async def test_tut_session_supplements_a_gap_and_ends_with_success(run, kb):
    llm = FakeLLM({"GapList": gaps("twierdzenie o residuach", "szereg Laurenta")})
    async with run() as r:
        session = r.start(llm=llm)
        state = await ended(session)
        assert state.termination.value == "sukces"
        (request,) = r.messages(G.ZADANIE_UZUPELNIENIA, P.REQUEST)
        assert (request.content["topic"], request.sender) == ("szereg Laurenta", "Diagnostyk-s1")
        assert len(session.student.got(G.KROK_NAUKI)) == 2
        (scope,) = r.messages(G.ZGLOSZENIE_OPANOWANIA_ZAKRESU)
        assert set(scope.content["gaps"].values()) == {"opanowana"}
        assert session.student.received[-1].gaia_protocol is G.ZAMKNIECIE_SESJI
    assert kb.count(SUBJECT) == 2


async def test_gap_without_materials_is_announced_and_the_rest_is_taught(run):
    llm = FakeLLM({"GapList": gaps("szereg Laurenta", "twierdzenie o residuach")})
    async with run(missing=["Laurenta"]) as r:
        session = r.start(llm=llm)
        assert (await ended(session)).termination.value == "sukces"
        (gap,) = session.student.got(G.KOMUNIKAT_LUKI)
        assert gap.content["topic"] == "szereg Laurenta"
        assert len(session.student.got(G.KROK_NAUKI)) == 1


async def test_mut_session_answers_supplements_and_announces_gaps(run):
    questions = ["twierdzenie o residuach?", "szereg Laurenta?", "mundial?"]
    async with run(missing=["mundial"]) as r:
        session = r.start(mode="MUT", questions=questions)
        assert (await ended(session)).termination.value == "neutralne"
        assert len(session.student.got(G.ODPOWIEDZ)) == 2
        assert [m.content["topic"] for m in session.student.got(G.KOMUNIKAT_LUKI)] == ["mundial?"]
        assert len(r.messages(G.ZADANIE_UZUPELNIENIA, P.REQUEST)) == 2


async def test_failed_initial_supplement_ends_the_session(run):
    async with run(missing=["residuach"]) as r:
        session = r.start()
        assert (await ended(session)).termination.value == "porażka"
        assert session.student.got(G.KOMUNIKAT_LUKI) and not session.student.got(G.WYBOR_TRYBU)


@pytest.mark.parametrize(
    "leave_at", [G.PROSBA_O_MATERIALY, G.WYBOR_TRYBU, G.WYWIAD_DIAGNOSTYCZNY, G.KONTROLA_ZROZUMIENIA]
)
async def test_student_who_leaves_ends_everything(run, leave_at):
    async with run(dead_letters=True) as r:
        session = r.start(leave_at=leave_at)
        assert (await ended(session)).termination.value == "neutralne"
        assert not r.system.running("Researcher-s1") and r.system.running(session.agents.reviewer.name)
        assert r.system.dead_letters == []


async def test_lasting_model_failure_tells_the_student_why(run):
    async with run() as r:
        session = r.start(llm=FakeLLM({"StepDraft": lambda user: 1 / 0}))
        assert (await ended(session)).termination.value == "neutralne"
        assert "techniczn" in session.student.received[-1].content["message"]


async def test_continued_session_has_the_goal_remembered_for_the_subject(run, kb):
    kb.remember_goal(SUBJECT, "twierdzenie o residuach")
    KnowledgeBaseWriter(kb).add_fragment(
        Fragment(subject=SUBJECT, content="Twierdzenie o residuach", source="w.pdf", source_type=SourceType.COURSE)
    )
    llm = FakeLLM()
    async with run() as r:
        session = r.start(llm=llm, new=False)
        assert (await ended(session)).termination.value == "sukces"
        assert not session.student.got(G.PROSBA_O_MATERIALY)
    assert "twierdzenie o residuach" in dict(llm.calls)["InterviewPlan"]


async def test_sessions_of_one_subject_share_the_reviewer_but_not_the_goal(run, kb):
    models = [FakeLLM({"GapList": gaps(topic)}) for topic in ("residua", "biegun")]
    async with run() as r:
        first = r.start("s1", llm=models[0], goal="cel pierwszy")
        second = r.start("s2", llm=models[1], goal="cel drugi")
        states = await asyncio.gather(ended(first), ended(second))
        assert [s.termination.value for s in states] == ["sukces"] * 2
        reviewers = {m.receiver for m in r.messages(G.PRZEKAZANIE_MATERIALOW, P.REQUEST)}
        assert reviewers == {first.agents.reviewer.name}
        assert r.system.restarts(first.agents.reviewer.name) == 0
    assert "cel pierwszy" in dict(models[0].calls)["GapList"] and "cel drugi" in dict(models[1].calls)["GapList"]


async def test_sessions_of_one_subject_must_share_the_knowledge_base(run, settings):
    async with run() as r:
        await ended(r.start("s1"))
        other = build_session_agents("s2", SUBJECT, settings=settings, llm=FakeLLM(), search=r.search)
        with pytest.raises(ValueError, match="knowledge base"):
            spawn_session(r.system, other, r.store)


def crash_supervisor(monkeypatch, session_id, *protocols):
    left, react = list(protocols), SupervisorActor._react

    def crashing(self, msg):
        if self.name.endswith(session_id) and msg.gaia_protocol in left:
            left.remove(msg.gaia_protocol)
            raise RuntimeError("crash")
        react(self, msg)

    monkeypatch.setattr(SupervisorActor, "_react", crashing)


async def test_restarted_supervisor_finishes_the_session(run, monkeypatch):
    crash_supervisor(monkeypatch, "s1", G.WYNIK_UZUPELNIENIA, G.ZGLOSZENIE_OPANOWANIA_ZAKRESU)
    async with run(dead_letters=True) as r:
        session = r.start()
        assert (await ended(session)).termination.value == "sukces"
        assert len(session.student.got(G.ZAMKNIECIE_SESJI)) == 1


async def test_session_that_gives_up_does_not_stop_the_others(run, monkeypatch):
    crash_supervisor(monkeypatch, "s1", *[G.ZAKONCZENIE_SESJI] * 9)
    async with run(dead_letters=True) as r:
        store_load, r.store.load = r.store.load, lambda session_id: None  # the state is lost as well
        failing = r.start("s1", leave_at=G.WYBOR_TRYBU)
        other = r.start("s2", leave_at=G.WYBOR_TRYBU, mode="MUT")
        await wait_until(lambda: failing.student.got(G.WYBOR_TRYBU))
        for _ in range(4):
            failing.student.say("Nadzorca-s1", G.ZAKONCZENIE_SESJI, P.CANCEL)
        assert await ended(failing) is None and failing.node.failure is not None
        assert (await ended(other)).termination.value == "neutralne"
        r.store.load = store_load
        again = r.start("s1")  # its name is free, and the old snapshot is not used
        assert (await ended(again)).termination.value == "sukces"


async def test_crashing_reviewer_does_not_stop_the_sessions(run, monkeypatch):
    from agentic_tutor.agents.reviewer_actor import ReviewerActor

    async def crash(self, msg):
        raise RuntimeError

    async with run(dead_letters=True) as r:
        session = r.start(leave_at=G.WYBOR_TRYBU)
        await ended(session)
        name = session.agents.reviewer.name
        monkeypatch.setattr(ReviewerActor, "on_przekazanie_materialow", crash)
        node_message = r.messages(G.PRZEKAZANIE_MATERIALOW, P.REQUEST)[0]
        for _ in range(4):
            r.system.router.send(node_message)
        await wait_until(lambda: not r.system.supervisor_names())
        monkeypatch.undo()
        assert not r.system.running(name)
        assert (await ended(r.start("s2"))).termination.value == "sukces"


async def test_stopping_the_system_releases_whoever_waits_for_a_session(run):
    async with run(dead_letters=True) as r:
        session = r.start(leave_at=None, mode="nic")  # asked for the mode again and again
        waiting = asyncio.create_task(session.wait())
        await wait_until(lambda: session.student.got(G.WYBOR_TRYBU))
        await r.system.stop()
        assert await asyncio.wait_for(waiting, 2) is None
