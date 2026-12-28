"""Document loader: student files → course materials (Report B §10.2).

Parsing lives in :mod:`agentic_tutor.tools.parsers` (TXT / MD / PDF / PPTX /
HTML, local files or ``http(s)://`` URLs) and splitting in
:mod:`agentic_tutor.tools.chunking`; this module only turns the text of each
document into :class:`~agentic_tutor.ontology.Material` chunks.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from urllib.parse import unquote, urlsplit

import httpx

from agentic_tutor.ontology import Material, SourceType
from agentic_tutor.tools.chunking import DEFAULT_OVERLAP, MAX_CHUNK_CHARS, chunk_text
from agentic_tutor.tools.parsers import SUPPORTED_SUFFIXES, MaterialError, is_url, parse_document

__all__ = [
    "DEFAULT_OVERLAP",
    "MAX_CHUNK_CHARS",
    "SUPPORTED_SUFFIXES",
    "MaterialError",
    "expand_paths",
    "load_course_materials",
    "load_named_material",
]


def expand_paths(paths: list[Path]) -> list[Path]:
    """Files are kept as given; a directory contributes its supported files (sorted)."""
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            found = sorted(p for p in path.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_SUFFIXES)
            if not found:
                raise MaterialError(f"{path}: katalog nie zawiera plików {sorted(SUPPORTED_SUFFIXES)}")
            files += found
        elif path.is_file():
            files.append(path)
        else:
            raise MaterialError(f"{path}: plik nie istnieje")
    return files


def load_course_materials(
    paths: list[Path | str],
    *,
    client: httpx.Client | None = None,
    max_chars: int = MAX_CHUNK_CHARS,
    overlap: int = DEFAULT_OVERLAP,
) -> list[Material]:
    """Course materials from local files, directories and ``http(s)://`` URLs.

    ``client`` is the HTTP client used for the URLs (kept open by the caller;
    a fresh one is created per call otherwise). Each document is split into
    chunks of at most ``max_chars`` characters; the source of the *i*-th chunk
    is ``<file name>#i`` for local files and ``<url>#i`` for URLs.
    """
    materials: list[Material] = []
    for item in paths:
        sources: list[Path | str] = [item] if is_url(item) else expand_paths([Path(item)])
        for source in sources:
            text = parse_document(source, client=client)
            materials += _materials(text, _document_name(source), _source_base(source), max_chars, overlap)
    return materials


def load_named_material(path: Path, name: str) -> list[Material]:
    """Course materials from the file ``path``, cited as ``name``: an upload is saved under a
    generated name, but the student should see their own."""
    settings = {"max_chars": MAX_CHUNK_CHARS, "overlap": DEFAULT_OVERLAP}
    return _materials(parse_document(path), name, name, **settings)


def _document_name(source: Path | str) -> str:
    if not is_url(source):
        return Path(source).name
    url = urlsplit(source)
    return unquote(url.path.rsplit("/", 1)[-1]) or url.netloc


def _source_base(source: Path | str) -> str:
    """What identifies the document in ``Material.source``: the file name or the URL."""
    return source if is_url(source) else Path(source).name


def _material_id(source: str, content: str) -> str:
    """Stable id, so that a file rejected in one session is recognised in the next ones."""
    # Undecodable bytes of a file name are surrogates in ``source``.
    data = f"{source}\n{content}".encode("utf-8", "surrogatepass")
    return "kurs-" + hashlib.sha256(data).hexdigest()[:16]


def _materials(
    text: str,
    name: str,
    base: str,
    max_chars: int,
    overlap: int,
) -> list[Material]:
    materials: list[Material] = []
    for i, chunk in enumerate(chunk_text(text, max_chars=max_chars, overlap=overlap), start=1):
        source = f"{base}#{i}"
        materials.append(
            Material(
                id=_material_id(source, chunk),
                title=f"{name} (część {i})",
                content=chunk,
                source=source,
                source_type=SourceType.COURSE,
            )
        )
    return materials
