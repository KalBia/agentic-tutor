"""Wiring: builds the agents of one session (agent model, section 8)."""

from __future__ import annotations

from dataclasses import dataclass

from agentic_tutor.acl import AgentType, agent_name
from agentic_tutor.agents.diagnostician import DiagnosticianAgent
from agentic_tutor.agents.researcher import ResearcherAgent
from agentic_tutor.agents.reviewer import ReviewerAgent
from agentic_tutor.agents.supervisor import SupervisorAgent
from agentic_tutor.agents.tutor import TutorAgent
from agentic_tutor.config import Settings
from agentic_tutor.llm import LLM, make_llm
from agentic_tutor.storage.knowledge_base import KnowledgeBase, open_knowledge_base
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
