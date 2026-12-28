"""Domain ontology (``bwb-nauka-v1``).

Every type here corresponds to a resource from the environment model
(Report B, section 3 "Model środowiska"). Polish names from the report are
kept in docstrings and in enum *values*, so transcripts and stored data use
the same vocabulary as the design documents.
"""

from __future__ import annotations

import uuid
from enum import StrEnum

from pydantic import BaseModel, Field


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------------------
# Session-level enums (Stan sesji)
# ---------------------------------------------------------------------------


class Mode(StrEnum):
    """stanSesji.tryb ∈ {brak, TUT, MUT}."""

    NONE = "brak"
    TUT = "TUT"  # learning with the tutor (NAUCZYCIEL)
    MUT = "MUT"  # question mode (MENTOR)


class Termination(StrEnum):
    """stanSesji.zakończenie ∈ {brak, sukces, porażka, neutralne}."""

    NONE = "brak"
    SUCCESS = "sukces"
    FAILURE = "porażka"
    NEUTRAL = "neutralne"


# ---------------------------------------------------------------------------
# Learning goal and materials
# ---------------------------------------------------------------------------


class LearningGoal(BaseModel):
    """Cel nauki — topic and scope of the student's learning.

    One object per session, shared by the Researcher, who stores what the student sent,
    and the Diagnostyk. The goal remembered per subject cannot serve them, because another
    session of the subject may replace it at any time.
    """

    subject: str
    description: str = ""

    @property
    def text(self) -> str:
        return self.description or self.subject


class SourceType(StrEnum):
    """Typ źródła fragmentu (kurs / zewnętrzny)."""

    COURSE = "kurs"
    EXTERNAL = "zewnętrzny"


class Material(BaseModel):
    """Materiał niezweryfikowany — a candidate before the Reviewer's verdict."""

    id: str = Field(default_factory=lambda: new_id("mat"))
    title: str
    content: str
    source: str  # file name, URL, ... — required for grounding / citations
    source_type: SourceType
    topics: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Verdicts and the knowledge base (BWB)
# ---------------------------------------------------------------------------


class VerdictKind(StrEnum):
    ACCEPTED = "zaakceptowany"
    NEEDS_REVISION = "wymaga uzupełnienia"
    REJECTED = "odrzucony"


class Verdict(BaseModel):
    """Werdykt — the Reviewer's assessment of a single material."""

    material_id: str
    kind: VerdictKind
    justification: str = ""
    fragment_ids: list[str] = Field(default_factory=list)


class FragmentStatus(StrEnum):
    ACCEPTED = "zaakceptowany"
    WITHDRAWN = "wycofany"


class Fragment(BaseModel):
    """A fragment of the subject knowledge base (BWB) with its metadata."""

    id: str = Field(default_factory=lambda: new_id("frag"))
    subject: str
    content: str
    source: str
    source_type: SourceType
    status: FragmentStatus = FragmentStatus.ACCEPTED
    topics: list[str] = Field(default_factory=list)
    related: list[str] = Field(default_factory=list)  # powiązania tematyczne
    difficulty: int = Field(default=3, ge=1, le=5)  # poziom trudności

    def citation(self) -> str:
        return f"[{self.id}] {self.source}"


# ---------------------------------------------------------------------------
# Supplement cycle (cykl uzupełniania)
# ---------------------------------------------------------------------------


class SupplementRequest(BaseModel):
    """Content of ZlecenieUzupełnieniaBazy (initial) or ŻądanieUzupełnienia (point)."""

    subject: str
    goal: str = ""  # empty from the Tutor, who may not read it; the Researcher fills it in
    topic: str
    initial: bool = False
    gap_id: str | None = None
    question: str | None = None
    course_materials: list[Material] = Field(default_factory=list)

    @property
    def is_point_request(self) -> bool:
        """A request about a single gap or question ends after the first acceptance."""
        return not self.initial


class SupplementResult(BaseModel):
    """Wynik uzupełnienia — success iff at least one material was accepted, or an
    initial order found the goal already covered by BWB."""

    success: bool
    new_fragment_ids: list[str] = Field(default_factory=list)
    attempts: int = 0  # final value of licznikPrób
    verdicts: list[Verdict] = Field(default_factory=list)
    already_covered: bool = False  # success without a new fragment
    error: str | None = None  # type of the last technical failure in the cycle, if there was one


# ---------------------------------------------------------------------------
# Diagnosis and teaching
# ---------------------------------------------------------------------------


class GapState(StrEnum):
    OPEN = "otwarta"
    MASTERED = "opanowana"
    UNCOVERED = "niepokryta"


class StepDecision(StrEnum):
    REPEAT = "powtórzenie"
    DEEPEN = "pogłębienie"
    MASTERED = "opanowana"


class TaughtStep(BaseModel):
    """A finished KROK, kept so that the next ones do not repeat it."""

    content: str
    question: str
    answer: str
    decision: StepDecision


class Gap(BaseModel):
    """Luka w wiedzy. Never removed from the list; only its state changes."""

    id: str = Field(default_factory=lambda: new_id("luka"))
    topic: str
    description: str = ""
    state: GapState = GapState.OPEN
    fragment_ids: list[str] = Field(default_factory=list)  # accepted BWB fragments covering the gap
    steps_taken: int = 0
    depth: int = 0  # increased by the "deepen" decision
    announced: bool = False  # KomunikatLuki already sent for an uncovered gap
    evidence: str = ""  # what the interview showed; the Tutor may not read the answers (Report B, 10.2)
    taught: list[TaughtStep] = Field(default_factory=list)


class InterviewItem(BaseModel):
    """Pytanie diagnostyczne + odpowiedź diagnostyczna + analysis note."""

    question: str
    answer: str | None = None
    analysis: str | None = None


class LearningStep(BaseModel):
    """Krok nauki + pytanie kontrolne, built only from accepted BWB fragments."""

    gap_id: str
    content: str
    control_question: str
    sources: list[str]  # fragment ids; non-empty (grounding)
    expected_answer: str = ""  # only for the Tutor, never sent to the student
