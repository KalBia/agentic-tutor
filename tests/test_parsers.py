"""Document parsers and the course-material loader: TXT / HTML / PDF / PPTX, files and URLs.

No network: URLs are served by an ``httpx.MockTransport``.
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import httpx
import pytest

from agentic_tutor.ontology import SourceType
from agentic_tutor.tools import parsers
from agentic_tutor.tools.documents import (
    SUPPORTED_SUFFIXES,
    MaterialError,
    load_course_materials,
)
from agentic_tutor.tools.parsers import html_to_text, parse_document

FIXTURES = Path(__file__).parent / "fixtures"

HTML = """<!doctype html>
<html><head><title>Zeszyt &amp; reszta</title>
<style>body { color: red; }</style>
<script>var ignored = "<p>not text</p>";</script></head>
<body>
<h1>Twierdzenie o&nbsp;residuach</h1>
<p>Czałka po konturze&#160;to 2&pi;i &middot; suma residu&oacute;w.
Druga linijka akapitu.</p>
<ul><li>pierwszy punkt</li><li>drugi punkt</li></ul>
<div>poza listą<br>nowe zdanie</div>
</body></html>
""".encode()


def _pdf(*lines: str) -> bytes:
    """A one-page PDF with Helvetica text lines (no external library needed)."""
    stream = " ".join(f"BT /F1 12 Tf 72 {720 - 14 * i} Td ({line}) Tj ET" for i, line in enumerate(lines))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources "
            b"<< /Font << /F1 5 0 R >> >> >>"
        ),
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


# --- HTML -------------------------------------------------------------------


def test_html_to_text_strips_scripts_styles_and_tags():
    text = html_to_text(HTML.decode("utf-8"))
    assert "var ignored" not in text and "color: red" not in text and "<p>" not in text
    assert "Zeszyt" not in text  # <title>/<head> is not body text
    assert text.split("\n\n") == [
        "Twierdzenie o residuach",
        "Czałka po konturze to 2πi · suma residuów. Druga linijka akapitu.",
        "pierwszy punkt",
        "drugi punkt",
        "poza listą",
        "nowe zdanie",
    ]


def test_html_page_furniture_is_dropped_and_main_content_preferred():
    page = (
        "<body><header><a>Logo</a><nav><a>Strona główna</a> | <a>Kontakt</a></nav></header>"
        "<aside>Polecane artykuły</aside>"
        "<main><h1>Residua</h1><p>Residuum to współczynnik a<sub>-1</sub>.</p></main>"
        "<footer>© Uczelnia</footer></body>"
    )
    assert html_to_text(page).split("\n\n") == ["Residua", "Residuum to współczynnik a-1."]

    # Without <main> / <article>: the whole body, minus nav, aside and footer.
    plain = "<body><nav>Menu</nav><h1>Residua</h1><p>Treść.</p><footer>Stopka</footer></body>"
    assert html_to_text(plain).split("\n\n") == ["Residua", "Treść."]


def test_html_file_is_parsed(tmp_path):
    (tmp_path / "page.html").write_bytes(HTML)
    assert "Twierdzenie o residuach" in parse_document(tmp_path / "page.html")
    (tmp_path / "page.htm").write_bytes(HTML)
    assert "drugi punkt" in parse_document(tmp_path / "page.htm")


def test_html_meta_charset_is_used_when_the_server_sends_none():
    latin2 = "<meta charset='iso-8859-2'>Zażółć gęślą jaźń".encode("iso-8859-2")
    assert "Zażółć gęślą jaźń" in parsers.parse_file("s.html", latin2)


# --- PPTX -------------------------------------------------------------------


def test_pptx_text_is_grouped_per_slide_with_notes():
    pytest.importorskip("pptx", reason="uv sync --extra docs")
    text = parse_document(FIXTURES / "deck.pptx")
    slide1, slide2 = text.split("\n\n")
    assert slide1.splitlines() == [
        "Slajd 1: Residua funkcji",
        "Residuum to współczynnik a_{-1} rozwinięcia Laurenta.",
        "Twierdzenie o residuach: całka = 2πi · suma residuów.",
        "Notatki: Przypomnieć o orientacji konturu.",
    ]
    assert slide2.splitlines() == [
        "Slajd 2: Bieguny",
        "Rząd | Przykład",
        "1 | 1/(z − z0)",
        "Tekst w grupie",
    ]


def test_pptx_slide_without_a_title_placeholder_is_read():
    pptx = pytest.importorskip("pptx")
    from pptx.util import Inches

    deck = pptx.Presentation()
    first = deck.slides.add_slide(deck.slide_layouts[1])
    first.shapes.title.text = "Twierdzenie o residuach"
    first.placeholders[1].text = "Całka = 2πi · suma residuów"
    blank = deck.slides.add_slide(deck.slide_layouts[6])  # "Blank": no title placeholder
    blank.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text_frame.text = (
        "Przykład: Res(1/z, 0) = 1"
    )
    buffer = io.BytesIO()
    deck.save(buffer)

    text = parsers.pptx_to_text(buffer.getvalue())
    assert text.split("\n\n") == [
        "Slajd 1: Twierdzenie o residuach\nCałka = 2πi · suma residuów",
        "Slajd 2\nPrzykład: Res(1/z, 0) = 1",
    ]


def test_pptx_without_library_gives_a_helpful_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "pptx", None)
    with pytest.raises(MaterialError, match="uv sync --extra docs"):
        parse_document(FIXTURES / "deck.pptx")


def test_damaged_pptx_is_a_material_error():
    with pytest.raises(MaterialError, match="PPTX"):
        parsers.parse_file("deck.pptx", b"PK\x03\x04 not really a package")


# --- PDF --------------------------------------------------------------------


def test_pdf_text_is_extracted():
    pytest.importorskip("pypdf", reason="uv sync --extra docs")
    text = parsers.parse_file("wyklad.pdf", _pdf("Residua i bieguny", "Druga linia"))
    assert "Residua i bieguny" in text and "Druga linia" in text


def test_pdf_without_library_gives_a_helpful_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "pypdf", None)
    with pytest.raises(MaterialError, match="uv sync --extra docs"):
        parsers.parse_file("wyklad.pdf", _pdf("Residua"))


# --- dispatcher -------------------------------------------------------------


def test_supported_suffixes_cover_every_parser():
    assert SUPPORTED_SUFFIXES == {".txt", ".md", ".pdf", ".pptx", ".html", ".htm"}


def test_unsupported_and_missing_files_raise_material_error(tmp_path):
    (tmp_path / "noext").write_text("x")
    with pytest.raises(MaterialError, match="nieobsługiwany format"):
        parse_document(tmp_path / "noext")
    (tmp_path / "sheet.xlsx").write_bytes(b"PK")
    with pytest.raises(MaterialError, match="nieobsługiwany format"):
        parse_document(tmp_path / "sheet.xlsx")
    with pytest.raises(MaterialError, match="plik nie istnieje"):
        parse_document(tmp_path / "missing.pdf")


def test_non_utf8_text_file_is_a_material_error(tmp_path):
    (tmp_path / "bad.md").write_bytes("Zażółć".encode("cp1250"))
    with pytest.raises(MaterialError, match="UTF-8"):
        parse_document(tmp_path / "bad.md")


def test_unknown_charset_label_falls_back_to_utf8():
    with pytest.raises(MaterialError, match="UTF-8"):  # strict for text files
        parsers.parse_file("notes.txt", "café".encode("latin-1"), content_type="text/plain; charset=x-bogus")
    html = parsers.parse_file("page.html", "<p>Zażółć</p>".encode(), content_type="text/html; charset=x-bogus")
    assert html == "Zażółć"  # lenient for web pages


# --- URLs -------------------------------------------------------------------


def test_url_is_fetched_and_parsed_as_html():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=HTML, headers={"content-type": "text/html; charset=utf-8"})

    with _client(handler) as client:
        text = parse_document("https://example.org/wyklad/residua.html", client=client)
    assert "Twierdzenie o residuach" in text
    assert requests[0].url == "https://example.org/wyklad/residua.html"
    assert "aasd-tutor" in requests[0].headers["user-agent"]


@pytest.mark.parametrize(
    ("url", "content_type"),
    [
        ("https://example.org/download", "application/pdf"),
        ("https://example.org/download?file=x.pdf", "application/pdf"),
    ],
)
def test_url_without_a_suffix_is_dispatched_on_content_type(url, content_type):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_pdf("Tylko z typu"), headers={"content-type": content_type})

    with _client(handler) as client:
        assert "Tylko z typu" in parse_document(url, client=client)


def test_url_with_an_unknown_content_type_is_rejected():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"MZ\x90\x00", headers={"content-type": "application/zip"})

    with _client(handler) as client, pytest.raises(MaterialError, match="nieobsługiwany format"):
        parse_document("https://example.org/download", client=client)


@pytest.mark.parametrize("status", [404, 500])
def test_url_http_error_is_a_material_error(status):
    client = _client(lambda request: httpx.Response(status, text="nope"))
    with client, pytest.raises(MaterialError, match=f"HTTP {status}"):
        parse_document("https://example.org/missing.html", client=client)


def test_url_network_error_is_a_material_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with _client(handler) as client, pytest.raises(MaterialError, match="ConnectError"):
        parse_document("https://example.org/down.html", client=client)


def test_malformed_url_is_a_material_error():
    with _client(lambda request: httpx.Response(200)) as client, pytest.raises(MaterialError):
        parse_document("https://example.org:port/x.html", client=client)


def test_download_is_capped(monkeypatch):
    monkeypatch.setattr(parsers, "MAX_DOWNLOAD_BYTES", 1000)
    with _client(lambda request: httpx.Response(200, content=b"<p>x</p>" * 10_000)) as client:
        data, _ = parsers.fetch_url("https://example.org/big.html", client=client)
    assert len(data) == 1000


# --- loader -----------------------------------------------------------------


def test_loader_accepts_urls(tmp_path):
    (tmp_path / "a.md").write_text("Szereg Laurenta", encoding="utf-8")
    url = "https://example.org/kurs/residua.html"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=HTML, headers={"content-type": "text/html"})

    with _client(handler) as client:
        materials = load_course_materials([url, tmp_path], client=client)
    assert [m.source for m in materials] == [f"{url}#1", "a.md#1"]
    assert materials[0].title == "residua.html (część 1)"
    assert "Twierdzenie o residuach" in materials[0].content
    assert all(m.source_type is SourceType.COURSE for m in materials)


def test_loader_directory_now_includes_pptx_and_html(tmp_path):
    pytest.importorskip("pptx", reason="uv sync --extra docs")
    (tmp_path / "deck.pptx").write_bytes((FIXTURES / "deck.pptx").read_bytes())
    (tmp_path / "page.html").write_bytes(HTML)
    materials = load_course_materials([tmp_path])
    assert [m.source for m in materials] == ["deck.pptx#1", "page.html#1"]
    assert materials[0].content.startswith("Slajd 1: Residua funkcji")
