"""Document parsers: a file or URL → readable text (Report B §10.2).

The dispatcher :func:`parse_document` is independent of chunking, so the
Researcher (web pages) and the student's course files share one code path.

* ``.txt`` / ``.md`` — read as UTF-8 text.
* ``.html`` / ``.htm`` — standard-library extraction: scripts, styles and tags
  are stripped, block elements delimit paragraphs.
* ``.pdf`` — needs the optional ``pypdf`` package.
* ``.pptx`` — needs the optional ``python-pptx`` package; text of all shapes
  grouped per slide, followed by the speaker notes.

The optional packages are installed with ``uv sync --extra docs``; when one
is missing the loader raises :class:`MaterialError` saying so.
"""

from __future__ import annotations

import codecs
import io
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

import httpx

#: File extensions the loader accepts (lower-case, with the dot).
SUPPORTED_SUFFIXES = {".txt", ".md", ".pdf", ".pptx", ".html", ".htm"}

#: Upper bound on how much of a web page is downloaded (protects the session
#: from huge or endless responses).
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024

USER_AGENT = "aasd-tutor/0.1 (course project; contact: the repository owners)"
FETCH_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html, text/plain, application/pdf;q=0.9, */*;q=0.1",
}

_URL_SCHEMES = ("http://", "https://")


class MaterialError(ValueError):
    """A source the student gave cannot be loaded as course material."""


def is_url(source: Path | str) -> bool:
    return isinstance(source, str) and source.lower().startswith(_URL_SCHEMES)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def parse_document(
    source: Path | str,
    *,
    client: httpx.Client | None = None,
    timeout: float = 30.0,
) -> str:
    """Readable text of a local file (``Path``) or of an ``http(s)://`` URL.

    ``client`` lets callers reuse a connection pool (and tests inject an
    ``httpx.MockTransport``); a client given here is not closed.
    """
    if is_url(source):
        return fetch_document(source, client=client, timeout=timeout)
    path = Path(source)
    if not path.is_file():
        raise MaterialError(f"{path}: plik nie istnieje")
    return parse_file(path.name, path.read_bytes())


def parse_file(name: str, data: bytes, *, content_type: str | None = None) -> str:
    """Text of an in-memory document, dispatched on the file name's extension
    or — when the extension says nothing — on the HTTP ``content_type``."""
    suffix = Path(name).suffix.lower()
    if suffix in SUPPORTED_SUFFIXES:
        kind = suffix
    else:
        kind = _kind_from_content_type(content_type)
        if kind is None:
            raise MaterialError(
                f"{name}: nieobsługiwany format „{suffix or '(brak rozszerzenia)'}” "
                f"— obsługiwane: {sorted(SUPPORTED_SUFFIXES)}"
            )
    if kind in {".txt", ".md"}:
        return _decode(data, _charset(content_type), strict=True)
    if kind in {".html", ".htm"}:
        html = _decode(data, _charset(content_type) or _sniff_charset(data), strict=False)
        return html_to_text(html)
    if kind == ".pdf":
        return _without_surrogates(pdf_to_text(data))
    return pptx_to_text(data)


def _without_surrogates(text: str) -> str:
    """Join surrogate pairs and replace lone halves with U+FFFD.

    A PDF with a broken font map can yield them. Such text cannot be encoded as UTF-8, so
    neither the model nor the knowledge base would take it.
    """
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def fetch_document(
    url: str,
    *,
    client: httpx.Client | None = None,
    timeout: float = 30.0,
) -> str:
    """Download ``url`` and return its text (HTML pages, PDF or plain text)."""
    if client is None:
        with httpx.Client(
            timeout=timeout, follow_redirects=True, headers=FETCH_HEADERS
        ) as own:
            data, content_type = fetch_url(url, client=own)
    else:
        data, content_type = fetch_url(url, client=client)
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1]) or urlsplit(url).netloc
    return parse_file(name, data, content_type=content_type)


def fetch_url(url: str, *, client: httpx.Client) -> tuple[bytes, str | None]:
    """Body of ``url`` (cut at :data:`MAX_DOWNLOAD_BYTES`) and its content type.

    Network and HTTP errors are reported as :class:`MaterialError`.
    """
    try:
        with client.stream("GET", url, headers=FETCH_HEADERS) as response:
            response.raise_for_status()
            content_type = response.headers.get("content-type")
            body = bytearray()
            for chunk in response.iter_bytes():
                room = MAX_DOWNLOAD_BYTES - len(body)
                if room <= 0:
                    break
                body += chunk[:room]
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        detail = _error_detail(exc)
        raise MaterialError(f"{url}: nie udało się pobrać ({detail})") from exc
    return bytes(body), content_type


def html_to_text(html: str) -> str:
    """Readable text of an HTML document: paragraphs separated by blank lines.

    Page furniture is dropped (``nav``, ``footer``, ``aside``, scripts, styles);
    when the page marks its content with ``<main>`` or ``<article>``, only that
    content is kept, so a web page does not start with its menu.
    """
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    parts = parser.content_parts if "".join(parser.content_parts).strip() else parser.parts
    lines = []
    for line in "".join(parts).split("\n"):
        line = re.sub(r"\s+", " ", line.replace("\xa0", " ")).strip()
        if line:
            lines.append(line)
    return "\n\n".join(lines)


def pdf_to_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise MaterialError("Obsługa PDF wymaga: uv sync --extra docs") from exc
    try:
        pages = PdfReader(io.BytesIO(data)).pages
        return "\n\n".join(page.extract_text() or "" for page in pages)
    except MaterialError:
        raise
    except Exception as exc:  # pypdf signals damaged files with several exception types
        raise MaterialError(f"Nie udało się odczytać PDF: {exc}") from exc


def pptx_to_text(data: bytes) -> str:
    """One ``Slajd n: title`` heading per slide, the text of all its shapes
    (groups and tables included) and the speaker notes."""
    try:
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE
    except ImportError as exc:
        raise MaterialError("Obsługa PPTX wymaga: uv sync --extra docs") from exc
    try:
        slides = Presentation(io.BytesIO(data)).slides
        sections = []
        for number, slide in enumerate(slides, start=1):
            title_shape = slide.shapes.title  # None on e.g. the "Blank" layout
            title = title_shape.text.strip() if title_shape is not None else ""
            title_id = title_shape.shape_id if title_shape is not None else None
            heading = f"Slajd {number}: {title}" if title else f"Slajd {number}"
            parts = [heading]
            parts += [
                line
                for shape in slide.shapes
                if shape.shape_id != title_id  # the title is already in the heading
                for line in _shape_lines(shape, MSO_SHAPE_TYPE)
            ]
            notes = _notes(slide)
            if notes:
                parts.append(f"Notatki: {notes}")
            sections.append("\n".join(parts))
    except MaterialError:
        raise
    except Exception as exc:  # python-pptx signals damaged packages in several ways
        raise MaterialError(f"Nie udało się odczytać PPTX: {exc}") from exc
    return "\n\n".join(sections)


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------

def _kind_from_content_type(content_type: str | None) -> str | None:
    if not content_type:
        return None
    mime = content_type.split(";", 1)[0].strip().lower()
    if mime in {"text/html", "application/xhtml+xml"}:
        return ".html"
    if mime == "application/pdf":
        return ".pdf"
    if mime in {"application/vnd.openxmlformats-officedocument.presentationml.presentation"}:
        return ".pptx"
    if mime.startswith("text/"):
        return ".txt"
    return None


def _charset(content_type: str | None) -> str | None:
    if not content_type:
        return None
    match = re.search(r"charset\s*=\s*\"?([\w.-]+)", content_type, re.IGNORECASE)
    return match.group(1) if match else None


_META_CHARSET_RE = re.compile(
    rb"""<meta[^>]+charset\s*=\s*["']?\s*([\w.-]+)""", re.IGNORECASE
)


def _sniff_charset(data: bytes) -> str | None:
    match = _META_CHARSET_RE.search(data[:4096])
    return match.group(1).decode("ascii") if match else None


def _decode(data: bytes, charset: str | None, *, strict: bool) -> str:
    try:
        encoding = codecs.lookup(charset or "utf-8").name
    except LookupError:
        encoding = "utf-8"  # an unknown charset label: read it as UTF-8
    if encoding == "utf-8":
        encoding = "utf-8-sig"  # drops a byte-order mark if present
    try:
        return data.decode(encoding, errors="strict" if strict else "replace")
    except UnicodeDecodeError as exc:
        name = "UTF-8" if encoding.startswith("utf-8") else encoding
        raise MaterialError(f"Plik nie jest zapisany w {name} — zapisz go jako UTF-8 ({exc})") from exc


def _error_detail(exc: httpx.HTTPError) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return f"{type(exc).__name__}: {exc}"


def _shape_lines(shape, group_type) -> list[str]:
    """Text lines of one shape; group shapes contribute their children."""
    if shape.shape_type == group_type.GROUP:
        return [line for child in shape.shapes for line in _shape_lines(child, group_type)]
    if getattr(shape, "has_table", False) and shape.has_table:
        return [" | ".join(cell.text.strip() for cell in row.cells) for row in shape.table.rows]
    if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
        return [line for para in shape.text_frame.paragraphs if (line := para.text.strip())]
    return []


def _notes(slide) -> str:
    if not slide.has_notes_slide:
        return ""
    frame = slide.notes_slide.notes_text_frame
    return frame.text.strip() if frame is not None and frame.text else ""


_SKIP_TAGS = {
    "script", "style", "noscript", "template", "svg", "title",
    "nav", "footer", "aside",  # page furniture: menus, footers, sidebars
}
_CONTENT_TAGS = {"main", "article"}  # when present, the page's own content

_BLOCK_TAGS = {
    "address", "article", "aside", "blockquote", "br", "caption", "dd", "details", "div",
    "dl", "dt", "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4",
    "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p", "pre", "section", "summary",
    "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []  # text of the whole document
        self.content_parts: list[str] = []  # text inside <main> / <article>
        self._skipped = 0
        self._content = 0

    def _emit(self, text: str) -> None:
        self.parts.append(text)
        if self._content:
            self.content_parts.append(text)

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skipped += 1
        elif tag in _BLOCK_TAGS:
            self._emit("\n")
        if tag in _CONTENT_TAGS:
            self._content += 1

    def handle_startendtag(self, tag, attrs):
        if tag not in _SKIP_TAGS and tag in _BLOCK_TAGS:
            self._emit("\n")

    def handle_endtag(self, tag):
        if tag in _CONTENT_TAGS:
            self._content = max(self._content - 1, 0)
        if tag in _SKIP_TAGS:
            self._skipped = max(self._skipped - 1, 0)
        elif tag in _BLOCK_TAGS:
            self._emit("\n")

    def handle_data(self, data):
        if not self._skipped:
            # Newlines inside the source are soft wraps, not paragraph breaks.
            self._emit(re.sub(r"[\r\n]+", " ", data))
