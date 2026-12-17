"""Dependency-free migration runner for the PostgreSQL + pgvector schema.

Usage::

    DATABASE_URL=postgresql://tutor:tutor@localhost:5432/agentic_tutor \\
        python -m agentic_tutor.kb.migrate status   # applied / pending migrations
        python -m agentic_tutor.kb.migrate up       # apply pending migrations

``up`` takes a session-level advisory lock, records every applied file in
``schema_migrations(version, name, applied_at)`` and runs each pending
``NNN_*.sql`` file (lexical order) in its own transaction.

Cosine (hnsw) indexes need a fixed number of dimensions, while
``bwb_fragments.embedding`` is an untyped ``vector`` so any embeddings model
fits. The index is therefore created separately, as an expression index on
``embedding::vector(N)``. Pass the dimension of your embeddings model once
``EMBEDDING_DIMS`` is known and ``up`` creates the index after migrating; the
``index`` command only (re)creates it::

    python -m agentic_tutor.kb.migrate up --dims 1536
    python -m agentic_tutor.kb.migrate index --dims 1536

``--dims`` falls back to the ``EMBEDDING_DIMS`` environment variable. Without
it every query still works; pgvector then ranks with an exact scan.

Migrations are plain SQL files in ``agentic_tutor/kb/migrations/``. There is no
down migration: BWB and the verdict register are append-only by design.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from psycopg import Connection
from psycopg.rows import tuple_row

DEFAULT_DATABASE_URL = "postgresql+psycopg://tutor:tutor@localhost:5432/agentic_tutor"  # = .env.example
MIGRATIONS_DIR = Path(__file__).parent / "migrations"
EMBEDDING_INDEX = "bwb_fragments_embedding_hnsw_idx"

_MIGRATION_FILE = re.compile(r"^(\d{3})_(.+)\.sql$")  # NNN_name.sql
_DIMS_IN_INDEXDEF = re.compile(r"vector\((\d+)\)")

SCHEMA_MIGRATIONS_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    integer PRIMARY KEY,
    name       text NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
)
"""


@dataclass(frozen=True)
class Migration:
    version: int  # NNN of the file name
    name: str  # rest of the file name, without the extension
    path: Path


@dataclass(frozen=True)
class Status:
    applied: list[tuple[int, str, object]]  # (version, name, applied_at)
    pending: list[Migration]
    embedding_index_dims: int | None


def database_url() -> str:
    """``$DATABASE_URL`` in libpq form, or the default when it is unset or empty.

    ``.env.example`` spells the URL the SQLAlchemy way (``postgresql+psycopg://``);
    the ``+psycopg`` dialect suffix is dropped, because psycopg connects itself.
    """
    url = os.environ.get("DATABASE_URL", "").strip() or DEFAULT_DATABASE_URL
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def connect(url: str | None = None) -> Connection:
    """Open an autocommit connection; every migration manages its own transaction."""
    return psycopg.connect(url or database_url(), autocommit=True)


def find_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    """All ``NNN_*.sql`` files of *directory* in lexical order."""
    found = []
    for path in directory.iterdir():
        match = _MIGRATION_FILE.match(path.name)
        if match and path.is_file():
            found.append(Migration(int(match[1]), match[2], path))
    return sorted(found, key=lambda m: m.path.name)


def _tuples(conn: Connection, sql: str, params: Sequence[Any] = ()) -> list[tuple]:
    """Query result as tuples, whatever row factory the connection uses."""
    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def _has_migrations_table(conn: Connection) -> bool:
    """False on a database no runner has touched yet (resolved through search_path)."""
    return _tuples(conn, "SELECT to_regclass('schema_migrations')")[0][0] is not None


def applied_versions(conn: Connection) -> dict[int, str]:
    if not _has_migrations_table(conn):
        return {}
    rows = _tuples(conn, "SELECT version, name FROM schema_migrations ORDER BY version")
    return {version: name for version, name in rows}


def pending_migrations(conn: Connection) -> list[Migration]:
    applied = applied_versions(conn)
    return [m for m in find_migrations() if m.version not in applied]


def status(conn: Connection) -> Status:
    """Applied and pending migrations; read-only (a fresh database has nothing applied)."""
    applied = (
        _tuples(conn, "SELECT version, name, applied_at FROM schema_migrations ORDER BY version")
        if _has_migrations_table(conn)
        else []
    )
    return Status(
        applied=applied,
        pending=pending_migrations(conn),
        embedding_index_dims=embedding_index_dims(conn),
    )


def apply_migrations(conn: Connection) -> list[Migration]:
    """Apply every pending migration, each in its own transaction. Returns the ones applied."""
    conn.execute(SCHEMA_MIGRATIONS_SQL)
    done: list[Migration] = []
    for migration in pending_migrations(conn):
        sql = migration.path.read_text(encoding="utf-8")
        try:
            with conn.transaction():
                conn.execute(sql)
                conn.execute(
                    "INSERT INTO schema_migrations(version, name) VALUES (%s, %s)",
                    (migration.version, migration.name),
                )
        except psycopg.Error as error:
            raise SystemExit(
                f"migration {migration.path.name} failed and was rolled back: {error}".rstrip()
            ) from error
        done.append(migration)
    return done


def lock(conn: Connection) -> None:
    """Serialise runners on this database (the lock lives until the session ends)."""
    conn.execute(
        "SELECT pg_advisory_lock(hashtextextended('agentic_tutor.kb.migrate:' || current_database(), 0))"
    )


def unlock(conn: Connection) -> None:
    conn.execute(
        "SELECT pg_advisory_unlock(hashtextextended('agentic_tutor.kb.migrate:' || current_database(), 0))"
    )


@contextmanager
def locked(conn: Connection) -> Iterator[None]:
    """Hold the runner's advisory lock for the block (``up`` and ``index`` both take it)."""
    with conn.transaction():
        lock(conn)
    try:
        yield
    finally:
        with conn.transaction():
            unlock(conn)


def migrate(conn: Connection, *, dims: int | None = None) -> Status:
    """Apply pending migrations under the advisory lock, then refresh the embedding index."""
    with locked(conn):
        conn.execute(SCHEMA_MIGRATIONS_SQL)
        apply_migrations(conn)
        if dims is not None:
            ensure_embedding_index(conn, dims)
    return status(conn)


def embedding_index_dims(conn: Connection) -> int | None:
    """Dimension of the cosine index, or None when the index does not exist."""
    # to_regclass resolves the name like CREATE INDEX does (through search_path).
    indexdef = _tuples(
        conn, "SELECT pg_get_indexdef(indexrelid) FROM pg_index WHERE indexrelid = to_regclass(%s)",
        (EMBEDDING_INDEX,),
    )
    if not indexdef:
        return None
    match = _DIMS_IN_INDEXDEF.search(indexdef[0][0])
    return int(match[1]) if match else None


def ensure_embedding_index(conn: Connection, dims: int) -> None:
    """Create the hnsw cosine index on ``embedding::vector(dims)``.

    An existing index for another dimension is replaced. Switching the
    embeddings model to another dimension also needs the old embeddings
    cleared first (``UPDATE bwb_fragments SET embedding = NULL``): the
    dimension trigger rejects new ones while old ones exist, and the index
    cannot be built over rows of another dimension.
    """
    if isinstance(dims, bool) or not isinstance(dims, int) or dims < 1:
        raise ValueError("embedding dimensions must be a positive integer")
    current = embedding_index_dims(conn)
    with conn.transaction():
        if current is not None and current != dims:
            conn.execute(f"DROP INDEX {EMBEDDING_INDEX}")
        # ``dims`` is validated above; a bind parameter cannot be a typmod.
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS {EMBEDDING_INDEX} ON bwb_fragments "
            f"USING hnsw ((embedding::vector({dims})) vector_cosine_ops)"
        )


def _print_status(status: Status) -> None:
    if not status.applied and not status.pending:
        print("no migrations found")
    for version, name, applied_at in status.applied:
        print(f"applied  {version:03d}_{name}.sql  {applied_at:%Y-%m-%d %H:%M:%S%z}")
    for migration in status.pending:
        print(f"pending  {migration.path.name}")
    if status.embedding_index_dims is None:
        print("embedding index: none (exact scans; pass --dims N to create it)")
    else:
        print(f"embedding index: hnsw cosine on embedding::vector({status.embedding_index_dims})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agentic_tutor.kb.migrate")
    parser.add_argument("command", nargs="?", default="status", choices=["status", "up", "index"])
    parser.add_argument(
        "--dims",
        type=int,
        default=None,
        help="embedding dimensions for the cosine index (default: $EMBEDDING_DIMS)",
    )
    args = parser.parse_args(argv)

    dims = args.dims
    if dims is None:
        env_dims = os.environ.get("EMBEDDING_DIMS", "").strip()
        if env_dims and not env_dims.isdigit():
            parser.error(f"EMBEDDING_DIMS must be an integer, got {env_dims!r}")
        dims = int(env_dims) if env_dims else None
    # Usage errors come before connecting, so they never wait for the database.
    if dims is not None and dims < 1:
        parser.error(f"--dims must be a positive integer, got {dims}")
    if args.command == "index" and dims is None:
        parser.error("index needs --dims N (or $EMBEDDING_DIMS)")

    try:
        conn = connect()
    except psycopg.OperationalError as error:
        # Neither the exception text nor the URL: both may contain the password.
        raise SystemExit(
            f"cannot connect to the database (DATABASE_URL): {type(error).__name__} — is PostgreSQL running?"
        ) from error
    with conn:
        if args.command == "status":
            _print_status(status(conn))
        elif args.command == "index":
            assert dims is not None  # checked above
            with locked(conn):  # never races a concurrent ``up --dims``
                ensure_embedding_index(conn, dims)
            print(f"embedding index: hnsw cosine on embedding::vector({dims})")
        else:
            _print_status(migrate(conn, dims=dims))
    return 0


if __name__ == "__main__":
    sys.exit(main())
