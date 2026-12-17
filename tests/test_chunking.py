"""Chunking invariants: size limit, overlap, no empty chunks, aware of paragraphs and sentences."""

from __future__ import annotations

import itertools

import pytest

from agentic_tutor.tools.chunking import MAX_CHUNK_CHARS, chunk_text

# ~250 characters each, stripped the way the chunker sees them
PARAS = [(f"Paragraf {i}. " + "lorem ipsum " * 20).strip() for i in range(10)]
TEXT = "\n\n".join(PARAS)


def test_small_text_is_one_chunk():
    assert chunk_text("Krótki tekst") == ["Krótki tekst"]


def test_empty_and_blank_text_give_no_chunks():
    assert chunk_text("") == []
    assert chunk_text("  \n\n  \n ") == []


def test_paragraphs_are_packed_up_to_the_limit():
    chunks = chunk_text(TEXT, max_chars=600)
    assert len(chunks) == 5  # two ~250-char paragraphs fit, three do not
    assert all(0 < len(c) <= 600 for c in chunks)
    assert chunks[0] == f"{PARAS[0]}\n\n{PARAS[1]}"
    assert chunks[-1] == f"{PARAS[8]}\n\n{PARAS[9]}"
    assert " ".join(c.replace("\n\n", " ") for c in chunks) == TEXT.replace("\n\n", " ")


def test_default_limit_is_the_bootstrap_constant():
    assert all(len(c) <= MAX_CHUNK_CHARS for c in chunk_text(TEXT * 20))


def test_oversized_paragraph_is_split_at_sentence_boundaries():
    sentences = [f"Zdanie numer {i} o residuach." for i in range(40)]
    text = " ".join(sentences)
    chunks = chunk_text(text, max_chars=120)
    assert len(chunks) > 1
    assert all(0 < len(c) <= 120 for c in chunks)
    assert all(c.endswith(".") for c in chunks)  # no sentence cut in the middle
    assert " ".join(chunks) == text


def test_overlong_sentence_is_split_at_word_boundaries():
    words = ["abcdefghij"] * 50
    text = " ".join(words)
    chunks = chunk_text(text, max_chars=47)
    assert all(0 < len(c) <= 47 for c in chunks)
    assert all(c.split() == words[: len(c.split())] for c in chunks)  # whole words only
    assert " ".join(chunks) == text


def test_single_word_longer_than_the_limit_is_cut():
    chunks = chunk_text("x" * 25, max_chars=10)
    assert chunks == ["x" * 10, "x" * 10, "x" * 5]


def test_text_without_spaces_is_never_dropped_or_oversized():
    chunks = chunk_text("ą" * 37, max_chars=10)
    assert [len(c) for c in chunks] == [10, 10, 10, 7]


def test_chunks_never_overlap_more_than_requested_chars():
    text = "\n\n".join(f"Para {i} " + "słowo " * 30 for i in range(12))
    for overlap in (0, 50, 200):
        chunks = chunk_text(text, max_chars=400, overlap=overlap)
        for previous, current in itertools.pairwise(chunks):
            shared = _longest_common_affix(previous, current)
            assert len(shared) <= overlap


def test_overlap_repeats_the_tail_of_the_previous_chunk():
    paragraphs = ["AAA " + "a" * 96, "BBB " + "b" * 96, "CCC " + "c" * 96, "DDD " + "d" * 96]
    chunks = chunk_text("\n\n".join(paragraphs), max_chars=210, overlap=110)
    # chunk 1 = first two paragraphs (201 chars); the next one starts with a copy
    # of paragraph 2 (100 chars <= overlap) and adds paragraph 3.
    assert chunks == [
        f"{paragraphs[0]}\n\n{paragraphs[1]}",
        f"{paragraphs[1]}\n\n{paragraphs[2]}",
        f"{paragraphs[2]}\n\n{paragraphs[3]}",
    ]
    assert all(len(c) <= 210 for c in chunks)


def test_overlap_is_dropped_when_the_next_unit_needs_the_room():
    # unit of 150 + overlap tail of 150 would exceed 200: the tail is dropped.
    paragraphs = ["a" * 150, "b" * 150, "c" * 150]
    chunks = chunk_text("\n\n".join(paragraphs), max_chars=200, overlap=150)
    assert chunks == paragraphs


def test_every_chunk_bring_new_content():
    text = " ".join(f"Zdanie {i}." for i in range(60))
    chunks = chunk_text(text, max_chars=90, overlap=60)
    assert all(c != p for c, p in itertools.pairwise(chunks))
    assert all(0 < len(c) <= 90 for c in chunks)


def test_crlf_and_indented_blank_lines_separate_paragraphs():
    chunks = chunk_text("Pierwszy.\r\n\r\n   \r\nDrugi.", max_chars=9)
    assert chunks == ["Pierwszy.", "Drugi."]


@pytest.mark.parametrize(
    ("max_chars", "overlap"),
    [(0, 0), (-5, 0), (10, 10), (10, -1), (10, 11)],
)
def test_invalid_limits_are_rejected(max_chars, overlap):
    with pytest.raises(ValueError):
        chunk_text("tekst", max_chars=max_chars, overlap=overlap)


def _longest_common_affix(previous: str, current: str) -> str:
    """Longest string that is a suffix of ``previous`` and a prefix of ``current``."""
    for size in range(min(len(previous), len(current)), 0, -1):
        if previous.endswith(current[:size]):
            return current[:size]
    return ""
