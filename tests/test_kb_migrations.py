"""pg: the migration runner and the safety rules the PostgreSQL schema enforces.

Every test gets its own fresh database (``fresh_db_url`` in ``conftest.py``;
``sandbox`` adds the migrations), so tests never share rows and never depend on
their order or on the state of ``TEST_DATABASE_URL`` — which matters, because
the schema forbids deleting anything.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg import errors

from agentic_tutor.kb import migrate

pg = pytest.mark.pg

ACCEPTED, WITHDRAWN = "zaakceptowany", "wycofany"


@pytest.fixture
def sandbox(fresh_db_url):
    """A connection to a fresh database with all migrations applied."""
    with psycopg.connect(fresh_db_url, autocommit=True) as conn:
        migrate.migrate(conn)
        yield conn


def insert_fragment(conn, *, status=ACCEPTED, source="src", embedding=None, **overrides):
    row = {
        "id": "frag-" + uuid.uuid4().hex[:8],
        "subject": "Analiza zespolona",
        "content": "Twierdzenie o residuach",
        "source": source,
        "source_type": "zewnętrzny",
        "status": status,
        "difficulty": 3,
        "embedding": embedding,
    } | overrides
    columns = ", ".join(row)
    placeholders = ", ".join(
        f"%({column})s::vector" if column == "embedding" else f"%({column})s" for column in row
    )
    conn.execute(f"INSERT INTO bwb_fragments({columns}) VALUES ({placeholders})", row)
    return row["id"]


def insert_verdict(conn, verdict=ACCEPTED, justification=""):
    conn.execute(
        "INSERT INTO verdict_register(subject, material_key, verdict, justification) "
        "VALUES (%s, %s, %s, %s)",
        ("Analiza zespolona", "mat-" + uuid.uuid4().hex[:8], verdict, justification),
    )


def fragment_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM bwb_fragments").fetchone()[0]


class TestFileOrdering:
    """No database needed."""

    def test_migrations_are_found_in_lexical_order(self, tmp_path: Path):
        for name in ["010_c.sql", "002_b.sql", "001_a.sql", "notes.txt", "001_a.sql.bak", "4_d.sql"]:
            (tmp_path / name).write_text("-- stub\n")
        names = [m.path.name for m in migrate.find_migrations(tmp_path)]
        assert names == ["001_a.sql", "002_b.sql", "010_c.sql"]

    def test_versions_and_names_are_parsed_from_the_file_name(self):
        first = migrate.find_migrations()[0]
        assert first.version == 1
        assert first.path.name == f"{first.version:03d}_{first.name}.sql"


class TestDefaultDatabase:
    """Without ``DATABASE_URL`` the runner must connect to the database of ``.env.example``."""

    def test_default_url_is_the_one_of_the_env_template(self, monkeypatch):
        monkeypatch.delenv("DATABASE_URL", raising=False)
        template = Path(__file__).resolve().parents[1] / ".env.example"
        (line,) = [l for l in template.read_text().splitlines() if l.startswith("DATABASE_URL=")]
        assert migrate.DEFAULT_DATABASE_URL == line.removeprefix("DATABASE_URL=")
        assert migrate.database_url() == "postgresql://tutor:tutor@localhost:5432/agentic_tutor"

    @pytest.mark.parametrize("scheme", ["postgresql://", "postgresql+psycopg://"])
    def test_env_url_is_returned_in_libpq_form(self, monkeypatch, scheme):
        monkeypatch.setenv("DATABASE_URL", f"{scheme}u:p@db.example:5432/x")
        assert migrate.database_url() == "postgresql://u:p@db.example:5432/x"

    def test_blank_env_url_falls_back_to_the_default(self, monkeypatch):
        monkeypatch.setenv("DATABASE_URL", "  ")
        assert migrate.database_url() == "postgresql://tutor:tutor@localhost:5432/agentic_tutor"


class TestCommandLineUsage:
    """Usage errors are reported before connecting (nothing listens on port 1)."""

    @pytest.mark.parametrize(
        ("args", "error"),
        [
            (["index"], "index needs --dims"),
            (["up", "--dims", "0"], "--dims must be a positive integer"),
        ],
    )
    def test_bad_dims_fail_without_a_database(self, args, error):
        env = dict(os.environ, DATABASE_URL="postgresql://nobody@127.0.0.1:1/none")
        env.pop("EMBEDDING_DIMS", None)
        result = subprocess.run(
            [sys.executable, "-m", "agentic_tutor.kb.migrate", *args],
            env=env, capture_output=True, text=True, check=False,
        )
        assert result.returncode == 2
        assert error in result.stderr
        assert "cannot connect" not in result.stderr


@pg
class TestRunner:
    def test_status_only_reads(self, fresh_db_url):
        with psycopg.connect(fresh_db_url, autocommit=True) as conn:
            status = migrate.status(conn)
            assert status.applied == []
            assert status.pending == migrate.find_migrations()
            assert conn.execute("SELECT to_regclass('schema_migrations')").fetchone()[0] is None

    def test_migrations_apply_twice_without_error(self, fresh_db_url):
        expected = [(m.version, m.name) for m in migrate.find_migrations()]
        with psycopg.connect(fresh_db_url, autocommit=True) as conn:
            assert [(m.version, m.name) for m in migrate.status(conn).pending] == expected
            first = migrate.migrate(conn)
            second = migrate.migrate(conn)  # nothing left to apply: a no-op, not an error
        for status in (first, second):
            assert status.pending == []
            assert [(version, name) for version, name, _ in status.applied] == expected

    def test_schema_migrations_records_each_file_once(self, sandbox):
        rows = sandbox.execute(
            "SELECT version, name FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert rows == [(m.version, m.name) for m in migrate.find_migrations()]

    def test_command_line_status_and_up(self, fresh_db_url):
        env = dict(os.environ, DATABASE_URL=fresh_db_url)
        for command, state in ((["status"], "pending"), (["up"], "applied"), (["status"], "applied")):
            result = subprocess.run(
                [sys.executable, "-m", "agentic_tutor.kb.migrate", *command],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            assert result.returncode == 0, result.stderr
            assert f"{state}  001_" in result.stdout
            if state == "applied":
                assert "pending" not in result.stdout

    def test_runner_lock_is_taken_and_released(self, fresh_db_url):
        key = "SELECT hashtextextended('agentic_tutor.kb.migrate:' || current_database(), 0)"
        with (
            psycopg.connect(fresh_db_url, autocommit=True) as first,
            psycopg.connect(fresh_db_url, autocommit=True) as second,
        ):
            migrate.lock(first)
            try:
                key_a, key_b = first.execute(key).fetchone()[0], second.execute(key).fetchone()[0]
                assert key_a == key_b
                assert second.execute("SELECT pg_try_advisory_lock(%s)", (key_a,)).fetchone() == (False,)
            finally:
                migrate.unlock(first)
            assert second.execute("SELECT pg_try_advisory_lock(%s)", (key_a,)).fetchone() == (True,)
            second.execute("SELECT pg_advisory_unlock(%s)", (key_a,))

    def test_failing_migration_is_rolled_back_and_not_recorded(self, sandbox, tmp_path, monkeypatch):
        broken = migrate.Migration(2, "broken", tmp_path / "002_broken.sql")
        broken.path.write_text("CREATE TABLE half (id int);\nSELECT 1/0;\n")
        monkeypatch.setattr(migrate, "find_migrations", lambda: [broken])
        monkeypatch.setattr(migrate, "applied_versions", lambda conn: {1: "bwb_and_verdict_register"})

        with pytest.raises(SystemExit, match="002_broken.sql failed"):
            migrate.apply_migrations(sandbox)

        assert sandbox.execute("SELECT to_regclass('half')").fetchone()[0] is None
        # 001 stays recorded; the broken 002 does not.
        assert sandbox.execute("SELECT version FROM schema_migrations").fetchall() == [(1,)]


@pg
class TestFragmentRules:
    def test_fragments_are_never_deleted(self, sandbox):
        fragment_id = insert_fragment(sandbox)

        with pytest.raises(errors.IntegrityError, match="append-only"):
            sandbox.execute("DELETE FROM bwb_fragments WHERE id = %s", (fragment_id,))
        with pytest.raises(errors.IntegrityError, match="append-only"):
            sandbox.execute("TRUNCATE bwb_fragments")

        assert fragment_count(sandbox) == 1

    def test_status_only_changes_from_accepted_to_withdrawn(self, sandbox):
        fragment_id = insert_fragment(sandbox)
        sandbox.execute("UPDATE bwb_fragments SET status = %s WHERE id = %s", (WITHDRAWN, fragment_id))
        status = sandbox.execute(
            "SELECT status FROM bwb_fragments WHERE id = %s", (fragment_id,)
        ).fetchone()[0]
        assert status == WITHDRAWN

        for old, new in [(WITHDRAWN, ACCEPTED), (WITHDRAWN, WITHDRAWN), (ACCEPTED, ACCEPTED)]:
            other = insert_fragment(sandbox, status=old)
            with pytest.raises(errors.IntegrityError, match="zaakceptowany -> wycofany"):
                sandbox.execute("UPDATE bwb_fragments SET status = %s WHERE id = %s", (new, other))

    def test_status_must_be_a_domain_state(self, sandbox):
        with pytest.raises(errors.CheckViolation):
            insert_fragment(sandbox, status="aktywny")

    @pytest.mark.parametrize(
        ("column", "value"),
        [
            ("id", "frag-other"),
            ("subject", "Algebra liniowa"),  # would shrink the BWB of the subject
            ("content", "unverified text"),  # would bypass the Reviewer
            ("source", "another-source"),
            ("source_type", "kurs"),
            ("created_at", "2000-01-01T00:00:00Z"),
        ],
    )
    def test_the_accepted_fragment_is_immutable(self, sandbox, column, value):
        fragment_id = insert_fragment(sandbox)
        with pytest.raises(errors.IntegrityError, match="is immutable"):
            sandbox.execute(f"UPDATE bwb_fragments SET {column} = %s WHERE id = %s", (value, fragment_id))
        count = sandbox.execute(
            "SELECT COUNT(*) FROM bwb_fragments WHERE subject = 'Analiza zespolona' AND id = %s",
            (fragment_id,),
        ).fetchone()[0]
        assert count == 1

    def test_embedding_and_metadata_stay_editable(self, sandbox):
        fragment_id = insert_fragment(sandbox)
        sandbox.execute(
            "UPDATE bwb_fragments SET embedding = %s::vector, topics = %s, related = %s, "
            "difficulty = 5 WHERE id = %s",
            ("[1,0,0]", '["residua"]', '["frag-x"]', fragment_id),
        )
        sandbox.execute("UPDATE bwb_fragments SET status = %s WHERE id = %s", (WITHDRAWN, fragment_id))
        row = sandbox.execute(
            "SELECT topics, related, difficulty, status, embedding IS NOT NULL FROM bwb_fragments "
            "WHERE id = %s",
            (fragment_id,),
        ).fetchone()
        assert row == (["residua"], ["frag-x"], 5, WITHDRAWN, True)

    def test_fragment_constraints(self, sandbox):
        with pytest.raises(errors.CheckViolation):
            insert_fragment(sandbox, source="")
        with pytest.raises(errors.CheckViolation):
            insert_fragment(sandbox, source_type="książka")
        for difficulty in (0, 6):
            with pytest.raises(errors.CheckViolation):
                insert_fragment(sandbox, difficulty=difficulty)
        with pytest.raises(errors.CheckViolation):
            insert_fragment(sandbox, topics='{"a": 1}')

        assert fragment_count(sandbox) == 0

    def test_subjects_store_the_latest_goal(self, sandbox):
        subject = "Algebra liniowa"
        sandbox.execute("INSERT INTO subjects(subject, goal) VALUES (%s, 'old')", (subject,))
        sandbox.execute(
            "INSERT INTO subjects(subject, goal) VALUES (%s, 'new') "
            "ON CONFLICT(subject) DO UPDATE SET goal = excluded.goal",
            (subject,),
        )
        goal = sandbox.execute("SELECT goal FROM subjects WHERE subject = %s", (subject,)).fetchone()
        assert goal == ("new",)


@pg
class TestVerdictRegisterRules:
    def test_justification_is_required_unless_accepted(self, sandbox):
        with pytest.raises(errors.CheckViolation):
            insert_verdict(sandbox, verdict="odrzucony")
        with pytest.raises(errors.CheckViolation):
            insert_verdict(sandbox, verdict="wymaga uzupełnienia")
        with pytest.raises(errors.CheckViolation):
            insert_verdict(sandbox, verdict="maybe")
        insert_verdict(sandbox, verdict="odrzucony", justification="brak związku z celem")
        insert_verdict(sandbox, verdict=ACCEPTED)

        rows = sandbox.execute(
            "SELECT verdict, justification FROM verdict_register ORDER BY id"
        ).fetchall()
        assert rows == [("odrzucony", "brak związku z celem"), (ACCEPTED, "")]

    def test_register_is_append_only(self, sandbox):
        insert_verdict(sandbox)
        for statement in (
            "UPDATE verdict_register SET justification = 'edited'",
            "DELETE FROM verdict_register",
            "TRUNCATE verdict_register",
        ):
            with pytest.raises(errors.IntegrityError, match="verdict_register is append-only"):
                sandbox.execute(statement)

        assert sandbox.execute("SELECT COUNT(*) FROM verdict_register").fetchone() == (1,)


@pg
class TestEmbeddingRules:
    def test_all_embeddings_share_one_dimension(self, sandbox):
        insert_fragment(sandbox, embedding="[1,0,0]")
        insert_fragment(sandbox, embedding="[0,1,0]")
        insert_fragment(sandbox)  # no embedding is fine
        with pytest.raises(errors.IntegrityError, match="3 dimensions, got 2"):
            insert_fragment(sandbox, embedding="[1,0]")

    def test_cosine_index_is_created_for_the_requested_dimension(self, sandbox):
        assert migrate.embedding_index_dims(sandbox) is None
        migrate.ensure_embedding_index(sandbox, 3)
        migrate.ensure_embedding_index(sandbox, 3)  # idempotent
        assert migrate.embedding_index_dims(sandbox) == 3

        migrate.ensure_embedding_index(sandbox, 4)  # replaced: no data to conflict with
        assert migrate.embedding_index_dims(sandbox) == 4

        with pytest.raises(ValueError):
            migrate.ensure_embedding_index(sandbox, 0)

    def test_index_refuses_a_dimension_the_data_does_not_have(self, sandbox):
        insert_fragment(sandbox, embedding="[1,0,0]")
        migrate.ensure_embedding_index(sandbox, 3)
        with pytest.raises(errors.DataError):
            migrate.ensure_embedding_index(sandbox, 4)
        assert migrate.embedding_index_dims(sandbox) == 3
