"""Wiring: builds the agents of one session (agent model, section 8) and starts them as actors."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from agentic_tutor.acl import AgentType, agent_name
from agentic_tutor.agents.diagnostician import DiagnosticianAgent
from agentic_tutor.agents.diagnostician_actor import DiagnosticianActor
from agentic_tutor.agents.researcher import ResearcherAgent
from agentic_tutor.agents.researcher_actor import ResearcherActor
from agentic_tutor.agents.reviewer import ReviewerAgent
from agentic_tutor.agents.reviewer_actor import ReviewerActor
from agentic_tutor.agents.session_actor import MODEL_RETRY_PAUSES
from agentic_tutor.agents.supervisor import SessionState, SupervisorAgent
from agentic_tutor.agents.supervisor_actor import SupervisorActor
from agentic_tutor.agents.tutor import TutorAgent
from agentic_tutor.agents.tutor_actor import TutorActor
from agentic_tutor.config import Settings
from agentic_tutor.llm import LLM, make_llm
from agentic_tutor.ontology import LearningGoal
from agentic_tutor.orchestrator import ActorSupervisor, ActorSystem
from agentic_tutor.storage.knowledge_base import KnowledgeBase, open_knowledge_base
from agentic_tutor.storage.sessions import SessionStore
from agentic_tutor.tools.search import MaterialSearch
from agentic_tutor.tools.web_search import make_material_search


@dataclass
class SessionAgents:
    """Per session: AgentStudenta [1], Nadzorca [1], Researcher [1],
    Diagnostyk [0..1], Tutor [0..1]; Reviewer [1 per subject] is shared."""

    session_id: str
    subject: str
    settings: Settings
    kb: KnowledgeBase
    student_name: str
    supervisor: SupervisorAgent
    researcher: ResearcherAgent
    reviewer: ReviewerAgent
    diagnostician: DiagnosticianAgent
    tutor: TutorAgent


def build_session_agents(
    session_id: str,
    subject: str,
    *,
    settings: Settings | None = None,
    kb: KnowledgeBase | None = None,
    reviewer: ReviewerAgent | None = None,
    llm: LLM | None = None,
    reviewer_llm: LLM | None = None,
    search: MaterialSearch | None = None,
) -> SessionAgents:
    settings = settings or Settings.from_env()
    kb = kb or open_knowledge_base(settings.data_dir, subject)
    llm = llm or make_llm(settings)
    if reviewer is None:
        if reviewer_llm is None:
            reviewer_llm = (
                make_llm(settings, model_name=settings.reviewer_model_name)
                if settings.reviewer_model_name
                else llm
            )
        reviewer = ReviewerAgent(subject, reviewer_llm, kb)
    search = search or make_material_search(settings)  # web search when configured, else the static catalog
    return SessionAgents(
        session_id=session_id,
        subject=subject,
        settings=settings,
        kb=kb,
        student_name=agent_name(AgentType.STUDENT, session_id),
        supervisor=SupervisorAgent(session_id),
        researcher=ResearcherAgent(
            session_id,
            llm,
            search,
            kb,
            reviewer,
            max_attempts=settings.max_attempts,
            coverage_min_score=settings.coverage_min_score,
        ),
        reviewer=reviewer,
        diagnostician=DiagnosticianAgent(
            session_id,
            llm,
            kb,
            max_questions=settings.max_interview_questions,
            max_gaps=settings.max_gaps,
            coverage_min_score=settings.coverage_min_score,
        ),
        tutor=TutorAgent(session_id, llm, kb, coverage_min_score=settings.coverage_min_score),
    )


class ActorSession:
    """A session running on actors. AgentStudenta belongs to the caller: spawn it on ``node``
    (or anywhere under the name ``SessionAgents.student_name``) and let it send StartSesji."""

    def __init__(self, system: ActorSystem, session_id: str) -> None:
        self.node: ActorSupervisor = system.add_supervisor(
            f"sesja-{session_id}", on_end=lambda node: self._ended.set()
        )
        self._ended = asyncio.Event()
        self._closed: SessionState | None = None

    async def wait(self) -> SessionState | None:
        """Wait until the actors of the session are stopped; its state after ZamknięcieSesji.

        None: there was no ZamknięcieSesji, because an actor kept crashing (``node.failure``)
        or the whole system was stopped.
        """
        await self._ended.wait()
        return self._closed

    def on_closed(self, state: SessionState) -> None:
        self._closed = state
        self.node.retire()


def spawn_session(
    system: ActorSystem,
    agents: SessionAgents,
    store: SessionStore,
    *,
    goal: str | None = None,
    pauses: tuple[float, ...] = MODEL_RETRY_PAUSES,
) -> ActorSession:
    """Start the actors of one session, and the Reviewer of its subject unless it is running.

    Sessions of one subject must be built with the same ``kb``; the Reviewer that is already
    running serves them all. The session always starts anew: a snapshot left under its id by another process is discarded.
    ``goal`` is for a continued session; without it, it has the last goal of the subject.
    """
    _spawn_reviewer(system, agents)
    session = ActorSession(system, agents.session_id)  # raises when this session is running
    store.discard(agents.session_id)
    # Of a continued session. In a new one the student gives the goal to the Researcher.
    learning_goal = LearningGoal(
        subject=agents.subject, description=goal or agents.kb.goal(agents.subject) or ""
    )
    names = {
        "student": agents.student_name,
        "researcher": agents.researcher.name,
        "tutor": agents.tutor.name,
    }
    session.node.spawn(
        agents.researcher.name,
        ResearcherActor,
        agents.researcher,
        student=agents.student_name,
        reviewer=agents.reviewer.name,
        goal=learning_goal,
        pauses=pauses,
    )
    session.node.spawn(
        agents.diagnostician.name,
        DiagnosticianActor,
        agents.diagnostician,
        subject=agents.subject,
        goal=learning_goal,
        pauses=pauses,
        **names,
    )
    session.node.spawn(
        agents.tutor.name,
        TutorActor,
        agents.tutor,
        subject=agents.subject,
        student=agents.student_name,
        researcher=agents.researcher.name,
        supervisor=agents.supervisor.name,
        max_steps=agents.settings.max_steps_per_gap,
        pauses=pauses,
    )
    session.node.spawn(
        agents.supervisor.name,
        SupervisorActor,
        agents.supervisor,
        subject=agents.subject,
        diagnostician=agents.diagnostician.name,
        store=store,
        on_closed=session.on_closed,
        **names,
    )
    return session


def _spawn_reviewer(system: ActorSystem, agents: SessionAgents) -> None:
    reviewer = agents.reviewer
    if system.running(reviewer.name):
        running = system.instance(reviewer.name)
        if not isinstance(running, ReviewerActor) or running.agent.kb is not agents.kb:
            raise ValueError(f"the sessions of {agents.subject!r} must share one knowledge base")
        return
    # Independent too, so that it does not stop the sessions. Those already running get no new
    # Reviewer: a material sent to it waits for the verdict timeout, later ones fail at once.
    node = system.add_supervisor(f"recenzent-{agents.subject}", on_end=lambda node: None)
    node.spawn(reviewer.name, ReviewerActor, reviewer)
