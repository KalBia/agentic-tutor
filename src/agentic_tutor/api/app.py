"""FastAPI application factory: REST API under ``/api``, WebSocket session, built React app at ``/``."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, File, Request, UploadFile
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from agentic_tutor.api.websocket import router as websocket_router
from agentic_tutor.tools.documents import SUPPORTED_SUFFIXES, MaterialError, load_course_materials

# Repository layout: src/agentic_tutor/api/app.py → <repo>/web/dist
DEFAULT_STATIC_DIR = Path(__file__).resolve().parents[3] / "web" / "dist"

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # per file; read per request (tests monkeypatch it)
MAX_UPLOAD_FILES = 20  # per request
MULTIPART_OVERHEAD = 1024 * 1024  # headers and boundaries allowed on top of the files
_COPY_CHUNK = 1024 * 1024

# What load_course_materials raises for an unreadable file: the parsers wrap library errors
# (pypdf, python-pptx) and decoding errors in MaterialError, a ValueError; reading may raise OSError.
PARSE_ERRORS = (ValueError, OSError)


class FileReport(BaseModel):
    """Result of one uploaded file."""

    name: str
    status: str = "ok"  # "ok" | "error"
    chunk_count: int = 0  # course materials parsed from the file
    error: str | None = None


class UploadReport(BaseModel):
    files: list[FileReport]


def create_app(static_dir: Path | None = None) -> FastAPI:
    """Builds the application. ``static_dir`` defaults to ``web/dist`` (served only if it exists)."""
    app = FastAPI(title="AASD Tutor", version="0.1.0")
    app.include_router(websocket_router, prefix="/api/ws")

    @app.middleware("http")
    async def limit_upload_size(request: Request, call_next):
        """413 before the body is read: Starlette would otherwise receive and spool the whole
        upload before the endpoint can check a file's size. (A request without a
        Content-Length is still bounded per file by the endpoint.)"""
        if request.url.path == "/api/materials":
            length = request.headers.get("content-length", "")
            limit = MAX_UPLOAD_FILES * MAX_UPLOAD_BYTES + MULTIPART_OVERHEAD
            if length.isdigit() and int(length) > limit:
                return JSONResponse(
                    status_code=413,
                    content={"detail": f"request too large: {length} bytes (max {limit})"},
                )
        return await call_next(request)

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    # A plain ``def``: FastAPI runs it in its thread pool, so parsing a large file does
    # not block the event loop (other requests, the WebSocket sessions).
    @app.post("/api/materials", response_model=UploadReport)
    def upload_materials(files: Annotated[list[UploadFile], File()]) -> UploadReport | JSONResponse:
        if len(files) > MAX_UPLOAD_FILES:
            return JSONResponse(
                status_code=400,
                content={"detail": f"too many files: {len(files)} (max {MAX_UPLOAD_FILES})"},
            )
        with tempfile.TemporaryDirectory(prefix="agentic-tutor-upload-") as tmp:
            reports = [_save_and_parse(Path(tmp), i, upload) for i, upload in enumerate(files)]
        return UploadReport(files=reports)

    static = DEFAULT_STATIC_DIR if static_dir is None else static_dir
    if static.is_dir():
        app.mount("/", StaticFiles(directory=str(static), html=True), name="web")
    return app


def _save_and_parse(directory: Path, index: int, upload: UploadFile) -> FileReport:
    """Saves one upload under a safe generated name and parses it as course materials."""
    name = Path(upload.filename or "").name
    suffix = Path(name).suffix.lower()
    if not name:
        return FileReport(name="", status="error", error="missing file name")
    if suffix not in SUPPORTED_SUFFIXES:
        return FileReport(
            name=name,
            status="error",
            error=f"unsupported file type {suffix or '(none)'!r}: supported are "
            + ", ".join(sorted(SUPPORTED_SUFFIXES)),
        )
    # Generated name: the client's file name never reaches the file system.
    target = directory / f"upload-{index}{suffix}"
    try:
        size = _copy_limited(upload.file, target)
        if size > MAX_UPLOAD_BYTES:
            return FileReport(
                name=name,
                status="error",
                error=f"file too large: more than {MAX_UPLOAD_BYTES} bytes",
            )
        materials = load_course_materials([target])
    except MaterialError as exc:  # reported per file, the other files are unaffected
        return FileReport(name=name, status="error", error=str(exc))
    except PARSE_ERRORS as exc:
        return FileReport(name=name, status="error", error=f"could not parse the file: {exc}")
    if not materials:
        return FileReport(name=name, status="error", error="no text could be extracted from the file")
    return FileReport(name=name, status="ok", chunk_count=len(materials))


def _copy_limited(source, target: Path) -> int:
    """Streams ``source`` to ``target`` and returns the bytes read; past the size limit it
    stops reading, so the result then only says "more than the limit"."""
    size = 0
    with target.open("wb") as out:
        while chunk := source.read(_COPY_CHUNK):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                break  # the partial copy is never parsed
            out.write(chunk)
    return size
