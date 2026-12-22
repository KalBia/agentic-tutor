"""FastAPI application factory: REST API under ``/api``, WebSocket session, built React app at ``/``."""

from __future__ import annotations

import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from agentic_tutor.agents.session_actor import MODEL_RETRY_PAUSES
from agentic_tutor.api.sessions import Uploads, WebSessions
from agentic_tutor.api.websocket import router as websocket_router
from agentic_tutor.config import Settings
from agentic_tutor.llm import LLM
from agentic_tutor.ontology import Material, SourceType
from agentic_tutor.orchestrator import ActorSystem
from agentic_tutor.tools.documents import SUPPORTED_SUFFIXES, MaterialError, load_named_material
from agentic_tutor.tools.search import MaterialSearch

# Repository layout: src/agentic_tutor/api/app.py → <repo>/web/dist
DEFAULT_STATIC_DIR = Path(__file__).resolve().parents[3] / "web" / "dist"

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # per file; read per request (tests monkeypatch it)
MAX_UPLOAD_FILES = 20  # per request
MULTIPART_OVERHEAD = 1024 * 1024  # headers and boundaries allowed on top of the files
_COPY_CHUNK = 1024 * 1024

# What load_named_material raises for an unreadable file: the parsers wrap library errors
# (pypdf, python-pptx) and decoding errors in MaterialError, a ValueError; reading may raise OSError.
PARSE_ERRORS = (ValueError, OSError)


FileError = Literal["no_name", "unsupported_type", "too_large", "unreadable", "no_text"]


class FileReport(BaseModel):
    """Result of one uploaded file. The page has its own text for every ``code``."""

    name: str
    status: Literal["ok", "error"] = "ok"
    id: str | None = None  # for ``start_session``
    chunk_count: int = 0  # course materials parsed from the file
    code: FileError | None = None
    error: str | None = None


class UploadReport(BaseModel):
    files: list[FileReport]


class GoalInfo(BaseModel):
    goal: str
    last_used: str  # ISO 8601, UTC
    achieved: bool


class SubjectInfo(BaseModel):
    subject: str
    goals: list[GoalInfo]


class SourceInfo(BaseModel):
    """A document of a subject. Its content stays on the server."""

    source: str
    type: SourceType
    added: str  # ISO 8601, UTC
    withdrawn: Literal["none", "some", "all"]


def create_app(
    static_dir: Path | None = None,
    *,
    settings: Settings | None = None,
    llm: LLM | None = None,
    search: MaterialSearch | None = None,
    pauses: tuple[float, ...] = MODEL_RETRY_PAUSES,
) -> FastAPI:
    """Builds the application. ``static_dir`` defaults to ``web/dist`` (served only if it exists);
    the settings, and with them the model and the search, to those of the environment."""
    settings = settings or Settings.from_env()
    uploads = Uploads()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with ActorSystem() as system:
            sessions = WebSessions(system, settings, uploads, llm=llm, search=search, pauses=pauses)
            app.state.sessions = sessions
            yield
        await sessions.close()

    app = FastAPI(title="AASD Tutor", version="0.1.0", lifespan=lifespan)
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
            reports = [_receive(Path(tmp), i, upload, uploads) for i, upload in enumerate(files)]
        return UploadReport(files=reports)

    # ``async def``: the knowledge bases are read only on the event loop, see api/sessions.py.
    @app.get("/api/subjects")
    async def subjects(request: Request) -> list[SubjectInfo]:
        sessions: WebSessions = request.app.state.sessions
        return [
            SubjectInfo(
                subject=name,
                goals=[
                    GoalInfo(goal=g.goal, last_used=_iso(g.last_used), achieved=g.achieved) for g in goals
                ],
            )
            for name, goals in sessions.library.subjects()
        ]

    @app.get("/api/materials")
    async def materials(request: Request, subject: str) -> list[SourceInfo]:
        sessions: WebSessions = request.app.state.sessions
        found = sessions.library.sources(subject)
        if found is None:
            raise HTTPException(status_code=404, detail="unknown subject")
        return [
            SourceInfo(source=s.source, type=s.source_type, added=_iso(s.added), withdrawn=s.withdrawn)
            for s in found
        ]

    static = DEFAULT_STATIC_DIR if static_dir is None else static_dir
    if static.is_dir():
        app.mount("/", StaticFiles(directory=str(static), html=True), name="web")
    return app


def _iso(stored: str) -> str:
    """SQLite's "YYYY-MM-DD HH:MM:SS" in UTC; without the zone a browser would read it as local."""
    return stored.replace(" ", "T") + "Z"


class _BadFileError(Exception):
    def __init__(self, code: FileError, error: str) -> None:
        super().__init__(error)
        self.code, self.error = code, error


def _receive(directory: Path, index: int, upload: UploadFile, uploads: Uploads) -> FileReport:
    name = Path(upload.filename or "").name
    try:
        materials = _save_and_parse(directory, index, upload, name)
    except _BadFileError as bad:  # the other files are unaffected
        return FileReport(name=name, status="error", code=bad.code, error=bad.error)
    return FileReport(name=name, id=uploads.add(materials), chunk_count=len(materials))


def _save_and_parse(directory: Path, index: int, upload: UploadFile, name: str) -> list[Material]:
    """Saves one upload under a safe generated name and parses it as course materials."""
    suffix = Path(name).suffix.lower()
    if not name:
        raise _BadFileError("no_name", "missing file name")
    if suffix not in SUPPORTED_SUFFIXES:
        supported = ", ".join(sorted(SUPPORTED_SUFFIXES))
        raise _BadFileError(
            "unsupported_type", f"unsupported file type {suffix or '(none)'!r}: supported are {supported}"
        )
    # Generated name: the client's file name never reaches the file system.
    target = directory / f"upload-{index}{suffix}"
    try:
        if _copy_limited(upload.file, target) > MAX_UPLOAD_BYTES:
            raise _BadFileError("too_large", f"file too large: more than {MAX_UPLOAD_BYTES} bytes")
        materials = load_named_material(target, name)
    except MaterialError as exc:
        raise _BadFileError("unreadable", str(exc)) from exc
    except PARSE_ERRORS as exc:
        raise _BadFileError("unreadable", f"could not parse the file: {exc}") from exc
    if not materials:
        raise _BadFileError("no_text", "no text could be extracted from the file")
    return materials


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
