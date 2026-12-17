"""Diagnostician agent — role DIAGNOSTYK.

Liveness:
  DIAGNOSTYK = ZlecenieDiagnozy . PrzygotowanieWywiadu . (WywiadDiagnostyczny . AnalizaOdpowiedzi)*
               . UstalenieListyLuk . POKRYCIE+ . PrzekazanieListyLuk
  POKRYCIE   = SprawdzeniePokryciaBWB . [ŻądanieUzupełnienia . WynikUzupełnienia . [AktualizacjaListyLuk]]

Safety:
  * listaLuk ⊆ zakres(celNauki); diagnostic questions concern zakres(celNauki)
  * coverage of every gap is checked before PrzekazanieListyLuk
  * żądanieUzupełnienia(l) ⇒ pokrycie(l, BWB) = ∅
  * l.stan = niepokryta ⇔ wynikUzupełnienia(l) = porażka

The interview itself (one question per graph step) is driven by the session
graph; this class holds the activities.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from agentic_tutor.acl import AgentType, agent_name
from agentic_tutor.agents.common import format_fragments
from agentic_tutor.llm import LLM
from agentic_tutor.ontology import Fragment, Gap, InterviewItem
from agentic_tutor.storage.knowledge_base import KnowledgeBase

INTERVIEW_SYSTEM = """\
You are the DIAGNOSTICIAN of a tutoring system. Prepare short diagnostic
questions (in Polish) that reveal what the student does and does not know with
respect to the learning goal. Base them on the knowledge-base fragments
(e.g. archival exam tasks). Stay strictly within the scope of the goal."""

ANALYSIS_SYSTEM = """\
You are the DIAGNOSTICIAN of a tutoring system. Assess the student's answer to a
diagnostic question in one or two Polish sentences: what is correct, what is
missing or wrong. Do not teach."""

GAPS_SYSTEM = """\
You are the DIAGNOSTICIAN of a tutoring system. From the interview, list the
student's knowledge gaps with respect to the learning goal. Each gap is one
narrow topic (a few words, in Polish) that can be taught in a few steps.
Include only topics within the scope of the goal. If there was no interview,
list the core topics of the goal."""


class InterviewPlan(BaseModel):
    questions: list[str] = Field(default_factory=list)


class AnswerAnalysis(BaseModel):
    analysis: str


class GapItem(BaseModel):
    topic: str
    description: str = ""


class GapList(BaseModel):
    gaps: list[GapItem]


class DiagnosticianAgent:
    agent_type = AgentType.DIAGNOSTICIAN

    def __init__(self, session_id: str, llm: LLM, kb: KnowledgeBase, *, max_questions: int, max_gaps: int,
                 coverage_min_score: float):
        self.session_id = session_id
        self.name = agent_name(AgentType.DIAGNOSTICIAN, session_id)
        self.llm = llm
        self.kb = kb
        self.max_questions = max_questions
        self.max_gaps = max_gaps
        self.coverage_min_score = coverage_min_score

    def prepare_interview(self, subject: str, goal: str) -> list[str]:  # PrzygotowanieWywiadu
        if self.max_questions <= 0:
            return []
        context = [s.fragment for s in self.kb.search(subject, goal, limit=5)]
        plan = self.llm.ask_structured(
            INTERVIEW_SYSTEM,
            f"Learning goal:\n{goal}\n\nKnowledge-base fragments:\n{format_fragments(context) or '(none)'}\n\n"
            f"Write at most {self.max_questions} questions.",
            InterviewPlan,
        )
        return [q.strip() for q in plan.questions if q.strip()][: self.max_questions]

    def analyze_answer(self, goal: str, item: InterviewItem) -> str:  # AnalizaOdpowiedzi
        return self.llm.ask_structured(
            ANALYSIS_SYSTEM,
            f"Learning goal:\n{goal}\n\nQuestion:\n{item.question}\n\nStudent answer:\n{item.answer}",
            AnswerAnalysis,
        ).analysis

    def determine_gaps(self, goal: str, interview: list[InterviewItem]) -> list[Gap]:  # UstalenieListyLuk
        transcript = "\n\n".join(
            f"Q: {i.question}\nA: {i.answer}\nAnalysis: {i.analysis}" for i in interview
        )
        result = self.llm.ask_structured(
            GAPS_SYSTEM,
            f"Learning goal:\n{goal}\n\nInterview:\n{transcript or '(no questions were asked)'}\n\n"
            f"List at most {self.max_gaps} gaps.",
            GapList,
        )
        seen: set[str] = set()
        gaps = []
        for item in result.gaps:
            key = item.topic.strip().lower()
            if key and key not in seen:
                seen.add(key)
                gaps.append(Gap(topic=item.topic.strip(), description=item.description))
        return gaps[: self.max_gaps]

    def check_coverage(self, subject: str, gap: Gap) -> list[Fragment]:  # SprawdzeniePokryciaBWB
        return self.kb.coverage(subject, f"{gap.topic} {gap.description}", min_score=self.coverage_min_score)
