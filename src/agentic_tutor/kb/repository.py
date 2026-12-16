"""PostgreSQL + pgvector repository for BWB and the verdict register.

:class:`PgKnowledgeBase` (read access) and :class:`PgKnowledgeBaseWriter`
(write access, owned by the Reviewer only) mirror the public methods and the
validation errors of the SQLite classes in
:mod:`agentic_tutor.storage.knowledge_base`. Plain parameterised SQL, no ORM.
The database itself refuses what the writer refuses (see
:mod:`agentic_tutor.kb`), so these rules hold even for other clients.

Search ranks *accepted* fragments of one subject:

* with a ``query_embedding``: by cosine distance on ``bwb_fragments.embedding``
  (score = 1 − distance, so 1 is identical); fragments without an embedding
  do not take part. Through the hnsw index the query sets
  ``hnsw.iterative_scan = strict_order`` itself, so filtering by subject does
  not drop results whatever the server default is (``strict_order`` in
  pgvector 1.0, ``off`` in 0.8; requires pgvector >= 0.8). pgvector stops after
  ``hnsw.max_scan_tuples`` (20 000 by default) visited rows;
* without one: by keyword overlap, the same scoring as the SQLite prototype,
  so the ``coverage_min_score`` threshold keeps its meaning.

A connection is not thread-safe: open one :class:`PgKnowledgeBase` per thread
(or fetch a connection from a pool per request).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Self

import psycopg
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from agentic_tutor.kb.migrate import database_url
from agentic_tutor.ontology import Fragment, FragmentStatus, SourceType, Verdict, VerdictKind
from agentic_tutor.storage.knowledge_base import ScoredFragment, tokens

_FRAGMENT_COLUMNS = "id, subject, content, source, source_type, status, topics, related, difficulty"


class PgKnowledgeBase:
    """Read access to BWB and the verdict register in PostgreSQL."""

    def __init__(self, conn: Connection[Any]):
        self.conn = conn

    def _rows(self, sql: str, params: Sequence[Any] = ()) -> list[dict]:
        """Rows as dicts. Uses its own row factory, leaving the connection's one alone."""
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params)
            return cur.fetchall()

    def _row(self, sql: str, params: Sequence[Any] = ()) -> dict | None:
        rows = self._rows(sql, params)
        return rows[0] if rows else None

    @classmethod
    def connect(cls, url: str | None = None) -> PgKnowledgeBase:
        """Open an autocommit connection to ``url`` (default: ``$DATABASE_URL``)."""
        return cls(psycopg.connect(url or database_url(), autocommit=True))

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self.conn.close()

    # -- fragments ---------------------------------------------------------

    def get(self, fragment_id: str) -> Fragment | None:
        row = self._row(f"SELECT {_FRAGMENT_COLUMNS} FROM bwb_fragments WHERE id = %s", (fragment_id,))
        return _row_to_fragment(row) if row else None

    def fragments(self, subject: str, *, only_accepted: bool = True) -> list[Fragment]:
        sql = f"SELECT {_FRAGMENT_COLUMNS} FROM bwb_fragments WHERE subject = %s"
        params: list[Any] = [subject]
        if only_accepted:
            sql += " AND status = %s"
            params.append(FragmentStatus.ACCEPTED.value)
        sql += " ORDER BY created_at, id"
        return [_row_to_fragment(r) for r in self._rows(sql, params)]

    def count(self, subject: str) -> int:
        return self._row("SELECT COUNT(*) AS n FROM bwb_fragments WHERE subject = %s", (subject,))["n"]

    def search(
        self,
        subject: str,
        query: str,
        *,
        limit: int = 5,
        query_embedding: Sequence[float] | None = None,
    ) -> list[ScoredFragment]:
        """Rank accepted fragments of *subject* (see the module docstring)."""
        if query_embedding is not None:
            return self._search_by_embedding(subject, query_embedding, limit)
        return self._search_by_keywords(subject, query, limit)

    def _search_by_embedding(
        self, subject: str, query_embedding: Sequence[float], limit: int
    ) -> list[ScoredFragment]:
        values = _check_embedding(query_embedding, "query embedding")
        stored = self._row(
            "SELECT vector_dims(embedding) AS dims FROM bwb_fragments "
            "WHERE subject = %s AND embedding IS NOT NULL LIMIT 1",
            (subject,),
        )
        if stored is not None and stored["dims"] != len(values):
            raise ValueError(
                f"query embedding has {len(values)} dimensions, "
                f"the embeddings of subject {subject!r} have {stored['dims']}"
            )
        with self.conn.transaction():
            # An hnsw index scan yields about hnsw.ef_search nearest candidates of the
            # whole table *before* the subject / status filter. Iterative scans keep
            # scanning until ``limit`` rows pass it, in exact order. pgvector 1.0 does
            # this by default, 0.8 does not, so the query does not rely on the default.
            self.conn.execute("SET LOCAL hnsw.iterative_scan = strict_order")
            rows = self._rows(
                _embedding_search_sql(len(values)),
                {
                    "subject": subject,
                    "status": FragmentStatus.ACCEPTED.value,
                    "query": _vector_literal(values),
                    "limit": limit,
                },
            )
        return [
            ScoredFragment(_row_to_fragment(row), max(0.0, 1.0 - row["distance"]))
            for row in rows
        ]

    def _search_by_keywords(self, subject: str, query: str, limit: int) -> list[ScoredFragment]:
        """Same ranking as the SQLite prototype: hits / min(|query|, 4)."""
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
        return [
            s.fragment
            for s in self.search(subject, topic, limit=limit)
            if s.score >= min_score
        ]

    def has_source(self, subject: str, source: str) -> bool:
        return self._row(
            "SELECT 1 FROM bwb_fragments WHERE subject = %s AND source = %s LIMIT 1",
            (subject, source),
        ) is not None

    # -- verdict register --------------------------------------------------

    def rejected_material_keys(self, subject: str) -> set[str]:
        rows = self._rows(
            "SELECT material_key FROM verdict_register WHERE subject = %s AND verdict = %s",
            (subject, VerdictKind.REJECTED.value),
        )
        return {row["material_key"] for row in rows}

    def verdict_history(self, subject: str) -> list[dict]:
        return self._rows(
            "SELECT material_key, verdict, justification, created_at FROM verdict_register "
            "WHERE subject = %s ORDER BY id",
            (subject,),
        )

    # -- subject metadata (not BWB content) --------------------------------

    def goal(self, subject: str) -> str | None:
        row = self._row("SELECT goal FROM subjects WHERE subject = %s", (subject,))
        return row["goal"] if row else None

    def remember_goal(self, subject: str, goal: str) -> None:
        """Store the learning goal so a *continued* session can reuse it."""
        with self.conn.transaction():
            self.conn.execute(
                "INSERT INTO subjects(subject, goal) VALUES (%s, %s) "
                "ON CONFLICT(subject) DO UPDATE SET goal = excluded.goal",
                (subject, goal),
            )


class PgKnowledgeBaseWriter:
    """Write access to BWB and the verdict register. Owned by the Reviewer only."""

    def __init__(self, kb: PgKnowledgeBase):
        self.kb = kb

    def add_fragment(self, fragment: Fragment) -> Fragment:
        if not fragment.source:
            raise ValueError("∀ f ∈ BWB : f.źródło ≠ ∅")
        if fragment.status is not FragmentStatus.ACCEPTED:
            raise ValueError("New fragments enter BWB as 'zaakceptowany'")
        with self.kb.conn.transaction():
            self.kb.conn.execute(
                "INSERT INTO bwb_fragments(id, subject, content, source, source_type, status, "
                "topics, related, difficulty) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    fragment.id,
                    fragment.subject,
                    fragment.content,
                    fragment.source,
                    fragment.source_type.value,
                    fragment.status.value,
                    Jsonb(fragment.topics),
                    Jsonb(fragment.related),
                    fragment.difficulty,
                ),
            )
        return fragment

    def set_embedding(self, fragment_id: str, embedding: Sequence[float]) -> None:
        """Store the embedding of a fragment (any dimension, one for the whole BWB)."""
        values = _check_embedding(embedding, "embedding")
        with self.kb.conn.transaction():
            cur = self.kb.conn.execute(
                "UPDATE bwb_fragments SET embedding = %s::vector WHERE id = %s",
                (_vector_literal(values), fragment_id),
            )
            if cur.rowcount != 1:
                raise ValueError(f"Fragment {fragment_id} is missing")

    def withdraw(self, fragment_id: str) -> Fragment:
        """ZmianaStatusuFragmentu: the only allowed transition is accepted → withdrawn."""
        with self.kb.conn.transaction():
            cur = self.kb.conn.execute(
                "UPDATE bwb_fragments SET status = %s WHERE id = %s AND status = %s",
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
        with self.kb.conn.transaction():
            self.kb.conn.execute(
                "INSERT INTO verdict_register(subject, material_key, verdict, justification) "
                "VALUES (%s, %s, %s, %s)",
                (subject, material_key, verdict.kind.value, verdict.justification),
            )


def _embedding_search_sql(dims: int) -> str:
    """KNN query for *dims*-dimensional embeddings; named parameters
    ``subject``, ``status``, ``query`` (pgvector literal), ``limit``.

    The ORDER BY expression is spelled exactly like the one of the hnsw index
    (see migrate.ensure_embedding_index), so the planner can use the index.
    """
    vector = f"embedding::vector({dims})"
    return (
        f"SELECT {_FRAGMENT_COLUMNS}, {vector} <=> %(query)s::vector AS distance "
        "FROM bwb_fragments "
        "WHERE subject = %(subject)s AND status = %(status)s AND embedding IS NOT NULL "
        f"ORDER BY {vector} <=> %(query)s::vector LIMIT %(limit)s"
    )


def _row_to_fragment(row: dict) -> Fragment:
    return Fragment(
        id=row["id"],
        subject=row["subject"],
        content=row["content"],
        source=row["source"],
        source_type=SourceType(row["source_type"]),
        status=FragmentStatus(row["status"]),
        topics=list(row["topics"]),
        related=list(row["related"]),
        difficulty=row["difficulty"],
    )


def _check_embedding(embedding: Sequence[float], what: str) -> list[float]:
    """*embedding* as a list of finite, non-all-zero floats."""
    try:
        values = [float(x) for x in embedding]
    except (TypeError, ValueError) as error:
        raise ValueError(f"{what} must be a sequence of numbers") from error
    if not values:
        raise ValueError(f"{what} must have at least one dimension")
    if not all(math.isfinite(x) for x in values):
        raise ValueError(f"{what} must contain only finite numbers")
    if not any(values):
        # pgvector returns NaN for the cosine distance of a zero vector.
        raise ValueError(f"{what} must not be the zero vector")
    return values


def _vector_literal(values: list[float]) -> str:
    """pgvector text representation, e.g. ``[0.1,0.2]``."""
    return "[" + ",".join(repr(x) for x in values) + "]"
