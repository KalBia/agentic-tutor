"""HTTP part of the web API: health, materials upload, static files."""

import asyncio
import re
import threading
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from agentic_tutor.api import app as app_module
from agentic_tutor.api.app import create_app
from agentic_tutor.tools.parsers import SUPPORTED_SUFFIXES


@pytest.fixture
def client():
    return TestClient(create_app(static_dir=Path("does-not-exist")))


def _md(text: str) -> bytes:
    return f"# Wykład\n\n{text}".encode()


def test_health(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_upload_parses_good_files(client):
    long_text = "\n\n".join(f"Akapit {i} " + "x" * 600 for i in range(4))  # > 2 chunks
    response = client.post(
        "/api/materials",
        files=[
            ("files", ("wyklad.md", _md(long_text), "text/markdown")),
            ("files", ("notatki.txt", b"Residua", "text/plain")),
        ],
    )
    assert response.status_code == 200
    files = response.json()["files"]
    assert files[0]["name"] == "wyklad.md"
    assert files[0]["status"] == "ok"
    assert files[0]["chunk_count"] >= 2
    assert (files[1]["name"], files[1]["status"], files[1]["chunk_count"]) == ("notatki.txt", "ok", 1)
    assert files[0]["id"] and files[1]["id"] and files[0]["id"] != files[1]["id"]


def test_upload_reports_bad_files_next_to_good_ones(client):
    response = client.post(
        "/api/materials",
        files=[
            ("files", ("wyklad.md", _md("Residua"), "text/markdown")),
            ("files", ("slajdy.png", b"\x89PNG", "image/png")),  # unsupported extension
            ("files", ("skan.pdf", b"this is not a pdf", "application/pdf")),  # unparsable
            ("files", ("notatki.txt", b"\xff\xfe\x00", "text/plain")),  # not UTF-8
            ("files", ("pusty.md", b"", "text/markdown")),  # no text
        ],
    )
    assert response.status_code == 200
    files = response.json()["files"]
    assert [f["status"] for f in files] == ["ok", "error", "error", "error", "error"]
    assert all(f["chunk_count"] == 0 and f["error"] and f["id"] is None for f in files[1:])
    assert [f["code"] for f in files[1:]] == ["unsupported_type", "unreadable", "unreadable", "no_text"]
    assert ".png" in files[1]["error"]
    assert "pdf" in files[2]["error"].lower()  # parser-specific message
    assert "utf-8" in files[3]["error"].lower()  # UTF-8 decoding failure


@pytest.mark.asyncio
async def test_parsing_an_upload_does_not_block_other_requests(monkeypatch):
    started, release = threading.Event(), threading.Event()

    def slow_parser(path, name):  # stands in for a large PDF / PPTX
        started.set()
        assert release.wait(2), "the test did not release the parser"
        return [object()]

    monkeypatch.setattr(app_module, "load_named_material", slow_parser)
    transport = httpx.ASGITransport(app=create_app(static_dir=Path("does-not-exist")))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        upload = asyncio.create_task(
            http.post("/api/materials", files=[("files", ("slajdy.md", b"x", "text/markdown"))])
        )
        assert await asyncio.to_thread(started.wait, 2)
        # The parser is still running; on a blocked event loop this would wait for it.
        health = await asyncio.wait_for(http.get("/api/health"), timeout=1)
        assert health.status_code == 200
        release.set()
        response = await upload
    assert response.json()["files"][0]["status"] == "ok"


def test_too_large_request_is_refused_before_it_is_parsed(client, monkeypatch):
    monkeypatch.setattr(app_module, "MAX_UPLOAD_FILES", 1)
    monkeypatch.setattr(app_module, "MAX_UPLOAD_BYTES", 1000)
    monkeypatch.setattr(app_module, "MULTIPART_OVERHEAD", 1000)
    monkeypatch.setattr(app_module, "load_named_material", lambda *args: pytest.fail("parsed"))
    response = client.post(
        "/api/materials",
        files=[("files", ("duzy.md", b"x" * 5000, "text/markdown"))],
    )
    assert response.status_code == 413
    assert "request too large" in response.json()["detail"]


def test_upload_rejects_oversized_file(client, monkeypatch):
    monkeypatch.setattr(app_module, "MAX_UPLOAD_BYTES", 64)
    response = client.post(
        "/api/materials",
        files=[("files", ("duzy.md", _md("x" * 2000), "text/markdown"))],
    )
    assert response.status_code == 200
    (report,) = response.json()["files"]
    assert report["status"] == "error"
    assert report["chunk_count"] == 0
    assert (report["code"], report["error"]) == ("too_large", "file too large: more than 64 bytes")


def test_upload_rejects_too_many_files(client, monkeypatch):
    monkeypatch.setattr(app_module, "MAX_UPLOAD_FILES", 1)
    response = client.post(
        "/api/materials",
        files=[("files", (f"{i}.md", _md("x"), "text/markdown")) for i in range(2)],
    )
    assert response.status_code == 400
    assert "too many files" in response.json()["detail"]


def test_upload_without_files_field_is_unprocessable(client):
    assert client.post("/api/materials", json={"files": []}).status_code == 422
    assert client.post("/api/materials", content=b"", headers={"Content-Type": "multipart/form-data"}).status_code in (
        400,
        422,
    )


def test_upload_valid_pdf(client):
    pytest.importorskip("pypdf")
    response = client.post(
        "/api/materials",
        files=[("files", ("wyklad.pdf", _minimal_pdf(), "application/pdf"))],
    )
    assert response.status_code == 200
    (report,) = response.json()["files"]
    assert (report["name"], report["status"], report["chunk_count"]) == ("wyklad.pdf", "ok", 1)


def _minimal_pdf() -> bytes:
    """A one-page PDF with a single text line (written by hand: pypdf only reads)."""
    stream = b"BT /F1 12 Tf 72 720 Td (Residua zespolone) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def test_serves_built_web_app_when_dist_exists(tmp_path):
    (tmp_path / "index.html").write_text("<h1>AASD Tutor</h1>", encoding="utf-8")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app.js").write_text("console.log('ok')", encoding="utf-8")
    with TestClient(create_app(static_dir=tmp_path)) as client:
        assert client.get("/").status_code == 200
        assert "AASD Tutor" in client.get("/").text
        assert client.get("/assets/app.js").status_code == 200
        assert client.get("/api/health").json() == {"status": "ok"}  # the API wins over static files
        assert client.get("/missing-page").status_code == 404


def test_without_dist_the_root_is_not_served(tmp_path):
    with TestClient(create_app(static_dir=tmp_path / "dist")) as client:
        assert client.get("/").status_code == 404


def test_the_web_app_offers_every_format_the_backend_parses():
    protocol = Path(__file__).resolve().parents[1] / "web" / "src" / "protocol.ts"
    match = re.search(r"ACCEPTED_EXTENSIONS = \[(.*?)\]", protocol.read_text(encoding="utf-8"))
    assert match, "ACCEPTED_EXTENSIONS not found in web/src/protocol.ts"
    assert set(re.findall(r'"(\.[a-z]+)"', match.group(1))) == SUPPORTED_SUFFIXES
