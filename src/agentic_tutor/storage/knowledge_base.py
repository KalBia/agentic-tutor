"""Persistent per-subject resources: BWB (knowledge base) and verdict registry.

Invariants from the environment model (§3.3) and the RECENZENT schema:

* BWB is persistent and shared by all sessions of one subject.
* Only the Reviewer writes to BWB — enforced by giving the
  :class:`KnowledgeBaseWriter` to the Reviewer only; everyone else gets the
  read-only :class:`KnowledgeBase`.
* Fragments are never deleted; status only goes ``zaakceptowany → wycofany``,
  so |BWB| never decreases.
* Every fragment has a non-empty source.
* The verdict registry is persistent; the Researcher reads it to skip
  materials rejected earlier, also in later sessions.

Storage is a single SQLite file. Retrieval is a naive keyword overlap — a
placeholder for an embedding index (see docs/design.md).
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agentic_tutor.ontology import Fragment, FragmentStatus, SourceType, Verdict, VerdictKind

_SCHEMA = """
CREATE TABLE IF NOT EXISTS fragments (
    id          TEXT PRIMARY KEY,
    subject     TEXT NOT NULL,
    content     TEXT NOT NULL,
    source      TEXT NOT NULL CHECK (length(source) > 0),
    source_type TEXT NOT NULL,
    status      TEXT NOT NULL,
    topics      TEXT NOT NULL,
    related     TEXT NOT NULL,
    difficulty  INTEGER NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS verdicts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    subject       TEXT NOT NULL,
    material_key  TEXT NOT NULL,
    verdict       TEXT NOT NULL,
    justification TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS subjects (
    subject TEXT PRIMARY KEY,
    goal    TEXT NOT NULL
);
-- Every goal whose materials were ready at least once (rule 2: a new session has a new goal).
CREATE TABLE IF NOT EXISTS goals (
    subject   TEXT NOT NULL,
    goal      TEXT NOT NULL,
    last_used TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now')),
    achieved  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (subject, goal)
);
-- Defence in depth: BWB is append-only.
CREATE TRIGGER IF NOT EXISTS fragments_no_delete BEFORE DELETE ON fragments
BEGIN SELECT RAISE(ABORT, 'BWB fragments are never deleted'); END;
"""

_WORD_RE = re.compile(r"\w{3,}", re.UNICODE)


STEM_CHARS = 6


def tokens(text: str) -> set[str]:
    """Lower-cased word prefixes: a crude stemmer for Polish inflection
    (residuach / residua / residuum → ``residu``)."""
    return {w.lower()[:STEM_CHARS] for w in _WORD_RE.findall(text)}


@dataclass
class ScoredFragment:
    fragment: Fragment
    score: float


# Older files have no table ``goals`` and only the last goal of a subject.
_KEEP_LAST_GOALS = """
INSERT INTO goals(subject, goal, last_used)
SELECT s.subject, s.goal, max(f.created_at) FROM subjects s JOIN fragments f ON f.subject = s.subject
GROUP BY s.subject
"""


@dataclass(frozen=True)
class RememberedGoal:
    goal: str
    last_used: str  # UTC, "YYYY-MM-DD HH:MM:SS[.fff]"
    achieved: bool  # some session with this goal ended with sukces


@dataclass(frozen=True)
class SourceSummary:
    """A document in BWB: its fragments differ only in the part number."""

    source: str
    source_type: SourceType
    added: str  # UTC, of its newest fragment
    withdrawn: Literal["none", "some", "all"]


_PART = re.compile(r"#\d+$")  # "wyklad.md#2", "https://...#2"


class KnowledgeBase:
    """Read access to BWB and the verdict registry."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        tables = {row[0] for row in self._conn.execute("SELECT name FROM sqlite_master")}
        self._conn.executescript(_SCHEMA)
        if "subjects" in tables and "goals" not in tables:
            with self._conn:
                self._conn.execute(_KEEP_LAST_GOALS)
        self._lock = threading.Lock()

    # -- fragments ---------------------------------------------------------

    def get(self, fragment_id: str) -> Fragment | None:
        row = self._conn.execute("SELECT * FROM fragments WHERE id = ?", (fragment_id,)).fetchone()
        return _row_to_fragment(row) if row else None

    def fragments(self, subject: str, *, only_accepted: bool = True) -> list[Fragment]:
        sql = "SELECT * FROM fragments WHERE subject = ?"
        params: tuple = (subject,)
        if only_accepted:
            sql += " AND status = ?"
            params += (FragmentStatus.ACCEPTED.value,)
        return [_row_to_fragment(r) for r in self._conn.execute(sql + " ORDER BY created_at", params)]

    def count(self, subject: str) -> int:
        return self._conn.execute(
            "SELECT COUNT(*) FROM fragments WHERE subject = ?", (subject,)
        ).fetchone()[0]

    def search(self, subject: str, query: str, *, limit: int = 5) -> list[ScoredFragment]:
        """Rank *accepted* fragments by keyword overlap with ``query``.

        Score = hits / min(|query|, 4), where topic matches count twice, so long
        LLM-generated topics are not penalised for their length.
        """
        q = tokens(query)
        if not q:
            return []
        scored = []
        for frag in self.fragments(subject):
            body = tokens(frag.content)
            topic = tokens(" ".join(frag.topics))
            hits = len(q & body) + len(q & topic)
            if hits:
                scored.append(ScoredFragment(frag, min(1.0, hits / min(len(q), 4))))
        scored.sort(key=lambda s: s.score, reverse=True)
        return scored[:limit]

    def coverage(self, subject: str, topic: str, *, min_score: float, limit: int = 4) -> list[Fragment]:
        """pokrycie(topic, BWB): accepted fragments relevant enough to teach from."""
        return [s.fragment for s in self.search(subject, topic, limit=limit) if s.score >= min_score]

    def has_source(self, subject: str, source: str) -> bool:
        return (
            self._conn.execute(
                "SELECT 1 FROM fragments WHERE subject = ? AND source = ? LIMIT 1", (subject, source)
            ).fetchone()
            is not None
        )

    def sources(self, subject: str) -> list[SourceSummary]:
        """The documents of a subject, newest first; withdrawn ones too."""
        rows = self._conn.execute(
            "SELECT source, source_type, status, created_at FROM fragments WHERE subject = ?", (subject,)
        )
        documents: dict[tuple[str, str], list[sqlite3.Row]] = {}
        for row in rows:
            documents.setdefault((_PART.sub("", row["source"]), row["source_type"]), []).append(row)
        summaries = []
        for (source, source_type), parts in documents.items():
            gone = sum(part["status"] == FragmentStatus.WITHDRAWN.value for part in parts)
            withdrawn = "none" if not gone else "all" if gone == len(parts) else "some"
            added = max(part["created_at"] for part in parts)
            summaries.append(SourceSummary(source, SourceType(source_type), added, withdrawn))
        return sorted(sorted(summaries, key=lambda s: s.source), key=lambda s: s.added, reverse=True)

    # -- verdict registry --------------------------------------------------

    def rejected_material_keys(self, subject: str) -> set[str]:
        rows = self._conn.execute(
            "SELECT material_key FROM verdicts WHERE subject = ? AND verdict = ?",
            (subject, VerdictKind.REJECTED.value),
        )
        return {r[0] for r in rows}

    def verdict_history(self, subject: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT material_key, verdict, justification, created_at FROM verdicts "
            "WHERE subject = ? ORDER BY id",
            (subject,),
        )
        return [dict(r) for r in rows]

    # -- subject metadata (not BWB content) --------------------------------

    def goal(self, subject: str) -> str | None:
        row = self._conn.execute("SELECT goal FROM subjects WHERE subject = ?", (subject,)).fetchone()
        return row[0] if row else None

    def remember_goal(self, subject: str, goal: str) -> None:
        """Store the learning goal so a *continued* session can reuse it."""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO subjects(subject, goal) VALUES (?, ?) "
                "ON CONFLICT(subject) DO UPDATE SET goal = excluded.goal",
                (subject, goal),
            )


    def subjects(self) -> list[str]:
        """Subjects kept in this file: "C" and "C++" share one."""
        rows = self._conn.execute("SELECT subject FROM fragments UNION SELECT subject FROM subjects")
        return [row[0] for row in rows]

    def goals(self, subject: str) -> list[RememberedGoal]:
        """Earlier goals, last used first."""
        rows = self._conn.execute(
            "SELECT goal, last_used, achieved FROM goals WHERE subject = ? ORDER BY last_used DESC, goal",
            (subject,),
        )
        return [RememberedGoal(goal, last_used, bool(achieved)) for goal, last_used, achieved in rows]

    def record_goal(self, subject: str, goal: str, *, achieved: bool = False) -> None:
        """Mark a goal as used now, and as achieved for good."""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO goals(subject, goal, achieved) VALUES (?, ?, ?) ON CONFLICT(subject, goal) "
                "DO UPDATE SET last_used = excluded.last_used, achieved = max(achieved, excluded.achieved)",
                (subject, goal, achieved),
            )


class KnowledgeBaseWriter:
    """Write access to BWB and the verdict registry. Owned by the Reviewer only."""

    def __init__(self, kb: KnowledgeBase):
        self.kb = kb

    def add_fragment(self, fragment: Fragment) -> Fragment:
        if not fragment.source:
            raise ValueError("∀ f ∈ BWB : f.źródło ≠ ∅")
        if fragment.status is not FragmentStatus.ACCEPTED:
            raise ValueError("New fragments enter BWB as 'zaakceptowany'")
        with self.kb._lock, self.kb._conn:
            self.kb._conn.execute(
                "INSERT INTO fragments(id, subject, content, source, source_type, status, topics, "
                "related, difficulty) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    fragment.id,
                    fragment.subject,
                    fragment.content,
                    fragment.source,
                    fragment.source_type.value,
                    fragment.status.value,
                    json.dumps(fragment.topics, ensure_ascii=False),
                    json.dumps(fragment.related, ensure_ascii=False),
                    fragment.difficulty,
                ),
            )
        return fragment

    def withdraw(self, fragment_id: str) -> Fragment:
        """ZmianaStatusuFragmentu: the only allowed transition is accepted → withdrawn."""
        with self.kb._lock, self.kb._conn:
            cur = self.kb._conn.execute(
                "UPDATE fragments SET status = ? WHERE id = ? AND status = ?",
                (FragmentStatus.WITHDRAWN.value, fragment_id, FragmentStatus.ACCEPTED.value),
            )
            if cur.rowcount != 1:
                raise ValueError(f"Fragment {fragment_id} is missing or already withdrawn")
        fragment = self.kb.get(fragment_id)
        assert fragment is not None
        return fragment

    def record_verdict(self, subject: str, material_key: str, verdict: Verdict) -> None:
        """ZapisUzasadnienia — persist the verdict and its justification."""
        if verdict.kind is not VerdictKind.ACCEPTED and not verdict.justification:
            raise ValueError("werdykt ≠ zaakceptowany ⇒ uzasadnienie ≠ ∅")
        with self.kb._lock, self.kb._conn:
            self.kb._conn.execute(
                "INSERT INTO verdicts(subject, material_key, verdict, justification) VALUES (?, ?, ?, ?)",
                (subject, material_key, verdict.kind.value, verdict.justification),
            )


def _row_to_fragment(row: sqlite3.Row) -> Fragment:
    return Fragment(
        id=row["id"],
        subject=row["subject"],
        content=row["content"],
        source=row["source"],
        source_type=SourceType(row["source_type"]),
        status=FragmentStatus(row["status"]),
        topics=json.loads(row["topics"]),
        related=json.loads(row["related"]),
        difficulty=row["difficulty"],
    )


def open_knowledge_base(data_dir: Path, subject: str) -> KnowledgeBase:
    """One SQLite file per subject (BWB is kept separately for each subject)."""
    return KnowledgeBase(knowledge_base_path(data_dir, subject))


def knowledge_base_path(data_dir: Path, subject: str) -> Path:
    slug = re.sub(r"[^\w]+", "_", subject.lower()).strip("_") or "default"
    slug = slug.encode()[:200].decode(errors="ignore")  # a file name may have 255 bytes
    return data_dir / f"{slug}.sqlite"
