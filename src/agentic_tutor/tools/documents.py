"""Document parser: student files → course materials (Report B §10.2).

Supports ``.txt`` / ``.md`` out of the box and ``.pdf`` when the optional
``pypdf`` dependency is installed (``uv sync --extra docs``). PPTX / HTML are
left as TODOs.
"""

from __future__ import annotations

from pathlib import Path

from agentic_tutor.ontology import Material, SourceType, new_id

MAX_CHUNK_CHARS = 1500
SUPPORTED_SUFFIXES = {".txt", ".md", ".pdf"}


class MaterialError(ValueError):
    """A path the student gave cannot be loaded as course material."""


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


def load_course_materials(paths: list[Path]) -> list[Material]:
    materials: list[Material] = []
    for path in expand_paths(paths):
        text = _read(path)
        for i, chunk in enumerate(_chunks(text), start=1):
            materials.append(
                Material(
                    id=new_id("kurs"),
                    title=f"{path.name} (część {i})",
                    content=chunk,
                    source=f"{path.name}#{i}",
                    source_type=SourceType.COURSE,
                )
            )
    return materials


def _read(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in {".txt", ".md"}:
        return path.read_text(encoding="utf-8")
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise MaterialError("Obsługa PDF wymaga: uv sync --extra docs") from exc
        return "\n\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
    raise MaterialError(
        f"{path}: nieobsługiwany format „{path.suffix or '(brak rozszerzenia)'}” "
        f"— obsługiwane: {sorted(SUPPORTED_SUFFIXES)} (TODO: PPTX, HTML)"
    )


def _chunks(text: str) -> list[str]:
    """Greedy paragraph packing into chunks of at most MAX_CHUNK_CHARS."""
    chunks: list[str] = []
    current = ""
    for para in (p.strip() for p in text.split("\n\n")):
        if not para:
            continue
        if current and len(current) + len(para) + 2 > MAX_CHUNK_CHARS:
            chunks.append(current)
            current = para
        else:
            current = f"{current}\n\n{para}" if current else para
    if current:
        chunks.append(current)
    return chunks
