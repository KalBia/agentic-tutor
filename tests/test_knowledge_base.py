import sqlite3

import pytest

from agentic_tutor.ontology import Fragment, FragmentStatus, SourceType, Verdict, VerdictKind
from agentic_tutor.storage.knowledge_base import KnowledgeBaseWriter, open_knowledge_base

S = "Analiza zespolona"


def frag(content="Twierdzenie o residuach: całka = 2πi suma residuów", source="src"):
    return Fragment(subject=S, content=content, source=source, source_type=SourceType.EXTERNAL,
                    topics=["residua"])


def test_search_returns_only_accepted_fragments(kb):
    w = KnowledgeBaseWriter(kb)
    a = w.add_fragment(frag())
    b = w.add_fragment(frag(source="other"))
    w.withdraw(b.id)
    ids = [s.fragment.id for s in kb.search(S, "residuach")]
    assert ids == [a.id]


def test_bwb_never_shrinks_and_withdraw_is_one_way(kb):
    w = KnowledgeBaseWriter(kb)
    f = w.add_fragment(frag())
    assert w.withdraw(f.id).status is FragmentStatus.WITHDRAWN
    assert kb.count(S) == 1
    with pytest.raises(ValueError):
        w.withdraw(f.id)
    with pytest.raises(sqlite3.DatabaseError):
        kb._conn.execute("DELETE FROM fragments")


def test_fragment_requires_source(kb):
    with pytest.raises(ValueError):
        KnowledgeBaseWriter(kb).add_fragment(frag(source=""))


def test_rejection_requires_justification_and_is_remembered(kb):
    w = KnowledgeBaseWriter(kb)
    with pytest.raises(ValueError):
        w.record_verdict(S, "m1", Verdict(material_id="m1", kind=VerdictKind.REJECTED))
    w.record_verdict(S, "m1", Verdict(material_id="m1", kind=VerdictKind.REJECTED, justification="off-topic"))
    assert kb.rejected_material_keys(S) == {"m1"}


# -- goals and documents, for the lists of the web page ------------------------


def use(kb, goal, **options):
    """The goals used before are older than this one by more than the precision of the clock."""
    kb._conn.execute("UPDATE goals SET last_used = datetime(last_used, '-1 hour')")
    kb.record_goal(S, goal, **options)


def goals(kb, subject=S):
    return [(g.goal, g.achieved) for g in kb.goals(subject)]


def test_goal_used_last_is_first_and_stays_achieved(kb):
    use(kb, "residua", achieved=True)
    use(kb, "szereg Laurenta")
    assert goals(kb) == [("szereg Laurenta", False), ("residua", True)]
    use(kb, "residua")
    assert goals(kb) == [("residua", True), ("szereg Laurenta", False)]
    assert goals(kb, "Algebra") == []


def test_goal_of_an_older_file_is_kept(tmp_path):
    kb = open_knowledge_base(tmp_path, S)
    KnowledgeBaseWriter(kb).add_fragment(frag())
    kb.remember_goal(S, "residua")
    kb.remember_goal("Bez materiałów", "x")
    assert goals(kb) == []  # its materials are still being verified
    kb._conn.execute("DROP TABLE goals")  # as older versions left it
    for _ in range(2):
        kb = open_knowledge_base(tmp_path, S)
        assert goals(kb) == [("residua", False)] and goals(kb, "Bez materiałów") == []


def test_parts_of_a_document_are_one_source(kb):
    w = KnowledgeBaseWriter(kb)
    for source in ("a.md#1", "a.md#2", "https://x.pl/p#1", "https://x.pl/p#teoria", "b.md#1"):
        fragment = w.add_fragment(frag(source=source))
        if source in ("a.md#2", "b.md#1"):
            w.withdraw(fragment.id)
    found = {d.source: d.withdrawn for d in kb.sources(S)}
    assert found == {"a.md": "some", "b.md": "all", "https://x.pl/p": "none", "https://x.pl/p#teoria": "none"}


def test_newest_document_is_first(kb):
    w = KnowledgeBaseWriter(kb)
    for source, day in (("stary.md#1", 1), ("nowy.md#1", 3), ("nowy.md#2", 2)):
        fragment = w.add_fragment(frag(source=source))
        kb._conn.execute("UPDATE fragments SET created_at = ? WHERE id = ?", (f"2026-12-0{day} 10:00:00", fragment.id))
    assert [(d.source, d.added) for d in kb.sources(S)] == [
        ("nowy.md", "2026-12-03 10:00:00"), ("stary.md", "2026-12-01 10:00:00"),
    ]  # fmt: skip


def test_long_subject_has_a_valid_file_name(tmp_path):
    open_knowledge_base(tmp_path, "ż" * 200).record_goal(S, "x")
    assert len(list(tmp_path.iterdir())) == 1
