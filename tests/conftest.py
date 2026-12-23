"""Test doubles: a deterministic LLM and a scripted student; fresh PostgreSQL databases."""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest
from langgraph.types import Command
from psycopg.conninfo import make_conninfo

from agentic_tutor.agents.diagnostician import AnswerAnalysis, GapItem, GapList, InterviewPlan
from agentic_tutor.agents.researcher import RevisedMaterial
from agentic_tutor.agents.reviewer import (
    CourseAssessment,
    InconsistencyAssessment,
    ReviewAssessment,
)
from agentic_tutor.agents.tutor import AnswerDraft, DecisionDraft, StepDraft
from agentic_tutor.config import Settings
from agentic_tutor.graph.session import build_session_graph
from agentic_tutor.graph.state import StudentPrompt, StudentReply
from agentic_tutor.runtime import build_session_agents
from agentic_tutor.storage.knowledge_base import KnowledgeBase

SUBJECT = "Analiza zespolona"


# ---------------------------------------------------------------------------
# PostgreSQL (tests marked ``pg``)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def db_url() -> str:
    """Server under test. Its own database is only used to create and drop others."""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    return url


@pytest.fixture
def fresh_db_url(db_url: str) -> Iterator[str]:
    """Connection string of a new, empty database, dropped after the test.

    BWB rows and verdicts can never be deleted (by design), so no test writes to
    the database of ``TEST_DATABASE_URL`` itself, nor depends on its state.
    """
    database = "test_" + uuid.uuid4().hex[:12]
    with psycopg.connect(db_url, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{database}"')
    try:
        yield make_conninfo(db_url, dbname=database)
    finally:
        with psycopg.connect(db_url, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE "{database}" WITH (FORCE)')


def _default_review(user: str) -> ReviewAssessment:
    candidate = user.split("Candidate material", 1)[-1]
    if "NIE-NA-TEMAT" in candidate:
        return ReviewAssessment(explains=True, verdict="odrzucony", justification="Materiał nie dotyczy celu nauki.")
    if "BŁĄD-MERYTORYCZNY" in candidate:
        return ReviewAssessment(explains=True, verdict="wymaga uzupełnienia", justification="Brakuje czynnika 2πi.")
    return ReviewAssessment(explains=True, verdict="zaakceptowany", justification="", topics=["residua"])


DEFAULT_HANDLERS: dict[str, Callable[[str], Any]] = {
    "ReviewAssessment": _default_review,
    "CourseAssessment": lambda u: CourseAssessment(
        related_to_goal="NIE-NA-TEMAT" not in u, readable=True, topics=["residua"]
    ),
    "InconsistencyAssessment": lambda u: InconsistencyAssessment(withdraw=True, justification="Błąd potwierdzony."),
    "RevisedMaterial": lambda u: RevisedMaterial(
        content=u.split("):\n", 1)[-1].replace("BŁĄD-MERYTORYCZNY", "") + " Całka = 2πi · suma residuów."
    ),
    "InterviewPlan": lambda u: InterviewPlan(questions=["Czym jest residuum?", "Jak liczyć całkę po konturze?"]),
    "AnswerAnalysis": lambda u: AnswerAnalysis(analysis="Odpowiedź częściowo poprawna."),
    "GapList": lambda u: GapList(gaps=[GapItem(topic="twierdzenie o residuach"), GapItem(topic="szereg Laurenta")]),
    "StepDraft": lambda u: StepDraft(content="Residuum to współczynnik a_{-1}.", control_question="Ile wynosi Res?"),
    "DecisionDraft": lambda u: DecisionDraft(
        correct=True,
        decision="opanowana" if "dobrze" in u.split("Student answer:")[-1] else "powtórzenie",
        feedback="ok",
    ),
    "AnswerDraft": lambda u: AnswerDraft(answer="Według bazy: całka = 2πi · suma residuów.", answerable=True),
}


class FakeLLM:
    def __init__(self, overrides: dict[str, Callable[[str], Any]] | None = None):
        self.handlers = {**DEFAULT_HANDLERS, **(overrides or {})}
        self.calls: list[tuple[str, str]] = []

    def ask(self, system: str, user: str) -> str:
        self.calls.append(("text", user))
        return "ok"

    def ask_structured(self, system, user, schema):
        self.calls.append((schema.__name__, user))
        return self.handlers[schema.__name__](user)

    def count(self, schema_name: str) -> int:
        return sum(1 for name, _ in self.calls if name == schema_name)


class EmptySearch:
    def search(self, subject, query, *, limit=5):
        return []


@pytest.fixture
def kb() -> KnowledgeBase:
    return KnowledgeBase(":memory:")


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path, max_steps_per_gap=3)


@pytest.fixture
def make_agents(kb, settings):
    def factory(llm=None, search=None, session_id=None):
        return build_session_agents(
            session_id or f"t{uuid.uuid4().hex[:4]}",
            SUBJECT,
            settings=settings,
            kb=kb,
            llm=llm or FakeLLM(),
            search=search,
        )

    return factory


def drive(agents, replies: Callable[[StudentPrompt], StudentReply], *, is_new: bool = True, max_turns: int = 50):
    """Run a whole session; ``replies`` plays the human. Returns (final state, prompts)."""
    graph = build_session_graph(agents)
    config = {"configurable": {"thread_id": agents.session_id}, "recursion_limit": 200}
    result = graph.invoke({"session_id": agents.session_id, "subject": SUBJECT, "is_new": is_new}, config)
    prompts: list[StudentPrompt] = []
    while result.get("__interrupt__"):
        assert len(prompts) < max_turns, "session did not terminate"
        prompt = StudentPrompt.model_validate(result["__interrupt__"][0].value)
        prompts.append(prompt)
        result = graph.invoke(Command(resume=replies(prompt).model_dump(mode="json")), config)
    return graph.get_state(config).values, prompts


def student(mode: str = "TUT", answer: str = "dobrze", goal: str = "twierdzenie o residuach",
            questions: list[str] | None = None):
    """A scripted student. In MUT mode it asks ``questions`` and then ends the session."""
    pending = list(questions or [])

    def reply(prompt: StudentPrompt) -> StudentReply:
        if prompt.expects == "materials":
            return StudentReply(goal=goal)
        if prompt.expects == "mode":
            return StudentReply(text=mode)
        if prompt.expects == "question":
            return StudentReply(text=pending.pop(0)) if pending else StudentReply(kind="end")
        return StudentReply(text=answer)

    return reply
