"""pg: ``PgKnowledgeBase`` / ``PgKnowledgeBaseWriter`` against PostgreSQL + pgvector.

The keyword ranking and the validation errors are checked against the SQLite
implementation, so both storages behave the same for the agents.
"""

from __future__ import annotations

import math
import random
import uuid
from datetime import datetime

import psycopg
import pytest
from psycopg import errors

from agentic_tutor.kb import migrate
from agentic_tutor.kb.repository import (
    PgKnowledgeBase,
    PgKnowledgeBaseWriter,
    _embedding_search_sql,
)
from agentic_tutor.ontology import Fragment, FragmentStatus, SourceType, Verdict, VerdictKind
from agentic_tutor.storage.knowledge_base import KnowledgeBase, KnowledgeBaseWriter

pytestmark = pytest.mark.pg

X, DIAG, Y = [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0]
ACCEPTED = FragmentStatus.ACCEPTED.value


@pytest.fixture
def conn(fresh_db_url):
    """A fresh database with all migrations applied (see ``fresh_db_url`` in conftest)."""
    with psycopg.connect(fresh_db_url, autocommit=True) as conn:
        migrate.migrate(conn)
        yield conn


@pytest.fixture
def pg(conn):
    """(writer, kb) on a fresh, migrated database."""
    kb = PgKnowledgeBase(conn)
    return PgKnowledgeBaseWriter(kb), kb


@pytest.fixture
def subject() -> str:
    return "Analiza zespolona " + uuid.uuid4().hex[:6]


def frag(subject, content="Twierdzenie o residuach: całka = 2πi suma residuów", source="src", **kwargs):
    return Fragment(subject=subject, content=content, source=source, source_type=SourceType.EXTERNAL,
                    topics=["residua"], **kwargs)


def test_add_fragment_round_trip(pg, subject):
    writer, kb = pg
    fragment = Fragment(
        subject=subject,
        content="Szereg Laurenta rozkłada funkcję w pierścieniu.",
        source="kurs.pdf s. 12",
        source_type=SourceType.COURSE,
        topics=["szeregi", "funkcje analityczne"],
        related=["residua"],
        difficulty=4,
    )

    assert writer.add_fragment(fragment) is fragment
    assert kb.get(fragment.id) == fragment
    assert kb.fragments(subject) == [fragment]
    assert kb.count(subject) == 1
    assert kb.has_source(subject, "kurs.pdf s. 12")
    assert not kb.has_source(subject, "other.pdf")
    assert kb.get("frag-missing") is None
    assert kb.fragments("Inny przedmiot") == []
    assert kb.count("Inny przedmiot") == 0


def test_validation_errors_are_the_same_as_in_sqlite(pg, subject):
    writer, _ = pg
    sqlite = KnowledgeBaseWriter(KnowledgeBase(":memory:"))

    def both(method, *args):
        outcomes = []
        for implementation in (sqlite, writer):
            with pytest.raises(ValueError) as raised:
                getattr(implementation, method)(*args)
            outcomes.append(str(raised.value))
        assert outcomes[0] == outcomes[1]
        return outcomes[0]

    assert "źródło" in both("add_fragment", frag(subject, source=""))
    assert "zaakceptowany" in both(
        "add_fragment", frag(subject, status=FragmentStatus.WITHDRAWN)
    )
    assert "uzasadnienie" in both(
        "record_verdict", subject, "m1", Verdict(material_id="m1", kind=VerdictKind.REJECTED)
    )
    assert "already withdrawn" in both("withdraw", "frag-missing")


def test_keyword_search_ranks_like_sqlite(pg, subject):
    writer, kb = pg
    sqlite = KnowledgeBase(":memory:")
    sqlite_writer = KnowledgeBaseWriter(sqlite)
    for content, source in [
        (frag(subject).content, "a"),
        ("Residua pozwalają liczyć całki po konturach.", "b"),
        ("Twierdzenie Liouville'a o funkcjach całkowitych.", "c"),
    ]:
        sqlite_writer.add_fragment(frag(subject, content, source).model_copy(update={"topics": []}))
        writer.add_fragment(frag(subject, content, source).model_copy(update={"topics": []}))

    ranking = [(s.fragment.source, s.score) for s in kb.search(subject, "residuach")]
    assert ranking == [(s.fragment.source, s.score) for s in sqlite.search(subject, "residuach")]
    assert ranking == [("a", 1.0), ("b", 1.0)]  # "c" does not mention residua
    assert len(kb.search(subject, "residuach")) == 2
    assert kb.search(subject, "   ") == []
    # pokrycie(topic, BWB) keeps only the fragments above the threshold.
    assert [f.source for f in kb.coverage(subject, "residua", min_score=0.5)] == ["a", "b"]
    assert [f.source for f in kb.coverage(subject, "residua", min_score=1.0)] == ["a", "b"]
    assert kb.coverage(subject, "residua", min_score=1.01) == []
    assert [f.source for f in kb.coverage(subject, "liouville'a", min_score=0.5)] == ["c"]


def test_search_ranks_by_cosine_distance(pg, subject):
    writer, kb = pg
    best = writer.add_fragment(frag(subject, content="A", source="a"))
    middle = writer.add_fragment(frag(subject, content="B", source="b"))
    far = writer.add_fragment(frag(subject, content="C", source="c"))
    unembedded = writer.add_fragment(frag(subject, content="D", source="d"))
    writer.set_embedding(best.id, X)
    writer.set_embedding(middle.id, DIAG)
    writer.set_embedding(far.id, Y)

    results = kb.search(subject, "unrelated words", query_embedding=X)

    assert [s.fragment.id for s in results] == [best.id, middle.id, far.id]
    assert unembedded.id not in {s.fragment.id for s in results}
    expected = [1.0, 1.0 - 0.292893, 0.0]
    assert all(math.isclose(s.score, e, abs_tol=1e-5) for s, e in zip(results, expected))
    assert [s.fragment.id for s in kb.search(subject, "x", query_embedding=X, limit=2)] == [
        best.id,
        middle.id,
    ]
    assert kb.search("Inny przedmiot", "x", query_embedding=X) == []


def test_withdrawn_fragments_stay_in_bwb_but_are_not_searched(pg, subject):
    writer, kb = pg
    kept = writer.add_fragment(frag(subject, source="a"))
    dropped = writer.add_fragment(frag(subject, source="b"))
    writer.set_embedding(kept.id, X)
    writer.set_embedding(dropped.id, DIAG)

    withdrawn = writer.withdraw(dropped.id)

    assert withdrawn.id == dropped.id and withdrawn.status is FragmentStatus.WITHDRAWN
    assert kb.count(subject) == 2
    assert [f.id for f in kb.fragments(subject)] == [kept.id]
    assert [f.id for f in kb.fragments(subject, only_accepted=False)] == [kept.id, dropped.id]
    assert [s.fragment.id for s in kb.search(subject, "residua", query_embedding=X)] == [kept.id]
    assert [s.fragment.id for s in kb.search(subject, "residua")] == [kept.id]
    assert kb.has_source(subject, "b")
    with pytest.raises(ValueError):
        writer.withdraw(dropped.id)


def test_verdicts_are_remembered_for_later_sessions(pg, subject):
    writer, kb = pg
    writer.record_verdict(subject, "m1", Verdict(material_id="m1", kind=VerdictKind.REJECTED,
                                                 justification="brak związku z celem"))
    writer.record_verdict(subject, "m2", Verdict(material_id="m2", kind=VerdictKind.ACCEPTED))
    writer.record_verdict(subject, "m3", Verdict(material_id="m3", kind=VerdictKind.NEEDS_REVISION,
                                                 justification="brak dowodu"))
    writer.record_verdict("Inny przedmiot", "m1", Verdict(material_id="m1", kind=VerdictKind.REJECTED,
                                                         justification="x"))

    assert kb.rejected_material_keys(subject) == {"m1"}
    assert kb.rejected_material_keys("bez werdyktów") == set()
    history = kb.verdict_history(subject)
    assert [(h["material_key"], h["verdict"], h["justification"]) for h in history] == [
        ("m1", "odrzucony", "brak związku z celem"),
        ("m2", "zaakceptowany", ""),
        ("m3", "wymaga uzupełnienia", "brak dowodu"),
    ]
    assert all(isinstance(h["created_at"], datetime) for h in history)


def test_goal_is_remembered(pg, subject):
    _, kb = pg
    assert kb.goal(subject) is None
    kb.remember_goal(subject, "twierdzenie o residuach")
    assert kb.goal(subject) == "twierdzenie o residuach"
    kb.remember_goal(subject, "szeregi Laurenta")
    assert kb.goal(subject) == "szeregi Laurenta"


def test_embeddings_are_validated(pg, subject):
    writer, kb = pg
    fragment = writer.add_fragment(frag(subject))
    writer.set_embedding(fragment.id, X)

    for bad in ([], [0.0, 0.0, 0.0], [1.0, float("nan"), 0.0], [1.0, "x", 0.0]):
        with pytest.raises(ValueError):
            writer.set_embedding(fragment.id, bad)
    with pytest.raises(ValueError, match="missing"):
        writer.set_embedding("frag-missing", X)

    for bad in ([1.0, 0.0], [], [0.0, 0.0, 0.0], [1.0, float("nan"), 0.0], [1.0, "x", 0.0]):
        with pytest.raises(ValueError):
            kb.search(subject, "x", query_embedding=bad)
    with pytest.raises(ValueError, match="2 dimensions"):
        kb.search(subject, "x", query_embedding=[1.0, 0.0])

    # The database is the second line of defence for a wrong dimension.
    other = writer.add_fragment(frag(subject, source="b"))
    with pytest.raises(errors.IntegrityError, match="3 dimensions, got 2"):
        writer.set_embedding(other.id, [1.0, 0.0])

    assert [s.fragment.id for s in kb.search(subject, "x", query_embedding=X)] == [fragment.id]


def insert_fragment(conn, **values):
    row = {
        "id": "frag-" + uuid.uuid4().hex[:8],
        "subject": "Analiza zespolona",
        "content": "Twierdzenie o residuach",
        "source": "src",
        "source_type": "zewnętrzny",
        "status": "zaakceptowany",
        "difficulty": 3,
        "embedding": None,
    } | values
    columns = ", ".join(row)
    placeholders = ", ".join(
        f"%({column})s::vector" if column == "embedding" else f"%({column})s" for column in row
    )
    conn.execute(f"INSERT INTO bwb_fragments({columns}) VALUES ({placeholders})", row)


def test_search_query_can_use_the_cosine_index(conn):
    insert_fragment(conn, embedding="[1,0,0]")
    migrate.ensure_embedding_index(conn, 3)
    indexdef = conn.execute(
        "SELECT pg_get_indexdef(to_regclass('bwb_fragments_embedding_hnsw_idx'))"
    ).fetchone()[0]
    assert "USING hnsw" in indexdef and "vector_cosine_ops" in indexdef

    # For a small subject the planner prefers the btree index on ``subject`` plus a
    # sort. With sorting disabled the cosine index is the only plan left, which proves
    # that the repository's ORDER BY expression is the indexed one.
    conn.execute("SET enable_sort = off")
    plan = conn.execute(
        "EXPLAIN " + _embedding_search_sql(3),
        {"subject": "Analiza zespolona", "status": ACCEPTED, "query": "[1,0,0]", "limit": 5},
    ).fetchall()
    assert any("Index Scan using bwb_fragments_embedding_hnsw_idx" in line[0] for line in plan)


def test_filtered_search_through_the_index_returns_every_requested_fragment(conn):
    """hnsw yields about ``hnsw.ef_search`` candidates of the whole table before the
    subject filter; a subject sharing the table with many others must not lose results.

    pgvector 1.0 scans iteratively by default, 0.8 does not: the session is set to the
    0.8 default (``off``) to check that the repository does not depend on it.
    """
    rng = random.Random(7)
    dims = 8

    def vector() -> list[float]:
        return [rng.gauss(0, 1) for _ in range(dims)]

    for s in range(20):
        for i in range(50):
            literal = "[" + ",".join(f"{x:.4f}" for x in vector()) + "]"
            insert_fragment(conn, id=f"frag-{s}-{i}", subject=f"Przedmiot {s}", embedding=literal)
    migrate.ensure_embedding_index(conn, dims)
    conn.execute("ANALYZE bwb_fragments")
    conn.execute("SET enable_sort = off")  # leaves the cosine index as the only plan
    conn.execute("SET hnsw.iterative_scan = off")  # pgvector 0.8's default
    query = vector()
    plan = conn.execute(
        "EXPLAIN " + _embedding_search_sql(dims),
        {"subject": "Przedmiot 7", "status": ACCEPTED, "limit": 10,
         "query": "[" + ",".join(map(str, query)) + "]"},
    ).fetchall()
    assert any("bwb_fragments_embedding_hnsw_idx" in line[0] for line in plan)

    found = PgKnowledgeBase(conn).search("Przedmiot 7", "", limit=10, query_embedding=query)

    assert len(found) == 10  # the subject has 50 fragments
    assert {s.fragment.subject for s in found} == {"Przedmiot 7"}
    scores = [s.score for s in found]
    assert scores == sorted(scores, reverse=True)


def test_duplicate_ids_are_rejected(pg, subject):
    writer, _ = pg
    writer.add_fragment(frag(subject, id="frag-same"))
    with pytest.raises(errors.UniqueViolation):
        writer.add_fragment(frag(subject, id="frag-same"))


def test_connect_reads_database_url_and_uses_the_public_schema(fresh_db_url, monkeypatch):
    subject = "Algebra liniowa " + uuid.uuid4().hex[:6]
    monkeypatch.setenv("DATABASE_URL", fresh_db_url)
    with PgKnowledgeBase.connect() as connected:
        migrate.migrate(connected.conn)  # the default path of `python -m agentic_tutor.kb.migrate up`
        writer = PgKnowledgeBaseWriter(connected)
        writer.add_fragment(frag(subject))
        writer.set_embedding(connected.fragments(subject)[0].id, X)
        assert [s.score for s in connected.search(subject, "x", query_embedding=X)] == [1.0]
    assert connected.conn.closed
