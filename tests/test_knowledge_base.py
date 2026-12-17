import sqlite3

import pytest

from agentic_tutor.ontology import Fragment, FragmentStatus, SourceType, Verdict, VerdictKind
from agentic_tutor.storage.knowledge_base import KnowledgeBaseWriter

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
