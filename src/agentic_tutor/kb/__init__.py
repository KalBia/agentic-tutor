"""PostgreSQL + pgvector storage for BWB and the verdict register.

Schema (``migrations/001_bwb_and_verdict_register.sql``):

* ``subjects(subject, goal)`` — learning goal of a subject.
* ``bwb_fragments`` — one row per knowledge-base fragment: ``id``,
  ``subject``, ``content``, ``source`` (NOT NULL, non-empty), ``source_type``,
  ``status`` (only ``zaakceptowany`` / ``wycofany``), ``topics`` and
  ``related`` (jsonb arrays), ``difficulty`` (1..5), ``embedding``
  (untyped ``vector``) and ``created_at``.
* ``verdict_register`` — append-only log: ``subject``, ``material_key``,
  ``verdict``, ``justification``, ``created_at``.

The database enforces the safety properties of docs/design.md itself:

* fragments can never be deleted (DELETE and TRUNCATE are rejected);
* ``status`` can only change ``zaakceptowany`` → ``wycofany`` — any other
  ``UPDATE`` of ``status`` is rejected;
* the accepted fragment itself never changes: ``id``, ``subject``,
  ``content``, ``source``, ``source_type`` and ``created_at`` are immutable
  (only ``embedding`` and the metadata ``topics``, ``related``, ``difficulty``
  may be updated), so |BWB| of a subject never decreases;
* a verdict other than ``zaakceptowany`` needs a non-empty justification;
* the verdict register rejects UPDATE, DELETE and TRUNCATE;
* all stored embeddings share one dimension.

Running migrations
------------------

Start PostgreSQL with pgvector (see ``docker-compose.yml``), then::

    python -m agentic_tutor.kb.migrate status      # applied / pending
    python -m agentic_tutor.kb.migrate up          # apply pending migrations

The command reads ``DATABASE_URL``, with the value of ``.env.example``
(``postgresql+psycopg://tutor:tutor@localhost:5432/agentic_tutor``) as the default; the
SQLAlchemy-style ``+psycopg`` suffix is accepted and dropped. Migrations are plain SQL
files in ``migrations/``; the runner (:mod:`agentic_tutor.kb.migrate`) applies
each one in its own transaction and records it in ``schema_migrations``.
The ``vector`` extension is installed in the first schema of ``search_path``
(``public`` by default), so clients must keep that schema in their own
``search_path``. pgvector >= 0.8 is required, and since it is not a trusted
extension, the first ``up`` needs a superuser unless an administrator created
the extension beforehand (the ``POSTGRES_USER`` of ``docker-compose.yml`` is one).
``status`` only reads.

``bwb_fragments.embedding`` is an untyped ``vector`` so any embeddings model
fits. A cosine (hnsw) index needs a fixed dimension, so it is created once the
model is known::

    python -m agentic_tutor.kb.migrate up --dims 1536   # or set $EMBEDDING_DIMS

Using the repository
--------------------

Use the modules directly (the package re-exports nothing, so that
``python -m agentic_tutor.kb.migrate`` does not import the whole package)::

    from agentic_tutor.kb.repository import PgKnowledgeBase, PgKnowledgeBaseWriter

    kb = PgKnowledgeBase.connect()          # $DATABASE_URL
    writer = PgKnowledgeBaseWriter(kb)      # give it to the Reviewer only

Tests that need a database are marked ``pg`` and run only when
``TEST_DATABASE_URL`` is set. Each test creates and drops its own database, so
the role needs ``CREATEDB`` and the database of the URL itself is never written::

    TEST_DATABASE_URL=postgresql://tutor:tutor@localhost:5433/tutor uv run pytest -m pg
"""
