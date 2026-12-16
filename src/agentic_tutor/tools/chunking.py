"""Text chunking (Report B §10.2): splitting a document into material-sized pieces.

Chunks are built greedily from *units*: a paragraph when it fits, otherwise its
sentences (a sentence longer than the limit is cut at word boundaries). Units
are packed while the chunk stays within ``max_chars``; a chunk may start with
the trailing units of the previous one (``overlap``) so no idea is cut in half.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: Default maximum chunk size in characters (as in the bootstrap loader).
MAX_CHUNK_CHARS = 1500

#: Default number of characters shared between consecutive chunks.
DEFAULT_OVERLAP = 0

_PARAGRAPH_RE = re.compile(r"\n\s*\n")
_SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+")


@dataclass(frozen=True)
class _Unit:
    text: str
    gap: str  # separator that precedes this unit in the source ("" for the first one)


def chunk_text(
    text: str,
    *,
    max_chars: int = MAX_CHUNK_CHARS,
    overlap: int = DEFAULT_OVERLAP,
) -> list[str]:
    """Split ``text`` into chunks of at most ``max_chars`` characters.

    Paragraphs (blocks separated by blank lines) are kept together while they
    fit; ``overlap`` characters at most of the previous chunk are repeated at
    the start of the next one (``0 <= overlap < max_chars``). No chunk is ever
    empty; empty or blank input gives ``[]``.
    """
    if max_chars <= 0:
        raise ValueError(f"max_chars must be positive, got {max_chars}")
    if not 0 <= overlap < max_chars:
        raise ValueError(f"overlap must satisfy 0 <= overlap < max_chars, got {overlap}")

    chunks: list[str] = []
    current: list[_Unit] = []  # units of the chunk being built
    length = 0  # length of the chunk being built
    for unit in _units(text, max_chars):
        if current and length + len(unit.gap) + len(unit.text) > max_chars:
            chunks.append(_join(current))
            # The overlap is only kept when the new unit still fits after it.
            tail = _overlap_tail(current, overlap)
            if tail and _length(tail) + len(unit.gap) + len(unit.text) > max_chars:
                tail = []
            current = tail
            length = _length(current)
        current.append(unit)
        length += (len(unit.gap) if length else 0) + len(unit.text)
    if current:
        chunks.append(_join(current))
    return chunks


def _units(text: str, max_chars: int) -> list[_Unit]:
    units: list[_Unit] = []
    for paragraph in _PARAGRAPH_RE.split(text.replace("\r\n", "\n").replace("\r", "\n")):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if len(paragraph) <= max_chars:
            units.append(_Unit(paragraph, "\n\n"))
            continue
        for sentence in _SENTENCE_RE.split(paragraph):
            sentence = sentence.strip()
            if not sentence:
                continue
            if len(sentence) <= max_chars:
                units.append(_Unit(sentence, " "))
                continue
            for piece, continuation in _hard_split(sentence, max_chars):
                # Pieces of one over-long word are glued back without a space.
                units.append(_Unit(piece, "" if continuation else " "))
    return units


def _hard_split(sentence: str, max_chars: int) -> list[tuple[str, bool]]:
    """Word-wrapped pieces of at most ``max_chars`` characters, as
    ``(piece, is_continuation)``; a continuation piece starts inside a word
    that was longer than the limit and must be glued to the previous piece."""
    atoms: list[tuple[str, bool]] = []
    for word in sentence.split():
        cut = [word[i : i + max_chars] for i in range(0, len(word), max_chars)]
        atoms += [(piece, i > 0) for i, piece in enumerate(cut)]
    pieces: list[tuple[str, bool]] = []
    line, continues = "", False
    for text, continuation in atoms:
        gap = "" if continuation or not line else " "
        if line and len(line) + len(gap) + len(text) <= max_chars:
            line += gap + text
            continue
        if line:
            pieces.append((line, continues))
        line, continues = text, continuation
    if line:
        pieces.append((line, continues))
    return pieces


def _length(units: list[_Unit]) -> int:
    """Length of the text formed by ``units`` (the first unit's gap is dropped)."""
    return sum(len(unit.text) + (len(unit.gap) if i else 0) for i, unit in enumerate(units))


def _join(units: list[_Unit]) -> str:
    return units[0].text + "".join(unit.gap + unit.text for unit in units[1:])


def _overlap_tail(units: list[_Unit], overlap: int) -> list[_Unit]:
    """Trailing units of a chunk whose total size is at most ``overlap``."""
    tail: list[_Unit] = []
    size = 0
    for unit in reversed(units):
        extra = len(unit.text) + (len(tail[-1].gap) if tail else 0)
        if size + extra > overlap:
            break
        tail.append(unit)
        size += extra
    tail.reverse()
    return tail
