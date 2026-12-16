-- 001: BWB fragments, verdict register and subject goals.
--
-- Every statement is idempotent (IF NOT EXISTS / OR REPLACE), so the file can
-- be re-applied with psql. The migrate runner wraps it in a transaction.
--
-- Enum values are the domain values of agentic_tutor.ontology
-- (FragmentStatus, SourceType, VerdictKind) and must stay identical to them.

-- pgvector is not a trusted extension: creating it needs a superuser (the
-- POSTGRES_USER of docker-compose.yml and CI is one). On a managed database,
-- have an administrator create it first; this statement is then a no-op.
CREATE EXTENSION IF NOT EXISTS vector;

-- ---------------------------------------------------------------------------
-- Subject metadata (not BWB content): the learning goal of a continued session.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS subjects (
    subject text PRIMARY KEY,
    goal    text NOT NULL
);

-- ---------------------------------------------------------------------------
-- BWB: fragments of verified knowledge, shared by all sessions of a subject.
--
-- Invariants (docs/design.md, "Safety properties enforced in code"):
--   * every fragment has a non-empty source;
--   * |BWB| never decreases: fragments are never deleted nor moved to another subject;
--   * status only changes zaakceptowany -> wycofany;
--   * what the Reviewer accepted stays as accepted: id, subject, content, source,
--     source_type and created_at never change (embedding and the metadata
--     topics, related and difficulty may be refined).
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS bwb_fragments (
    id          text PRIMARY KEY,
    subject     text NOT NULL,
    content     text NOT NULL,
    -- ∀ f ∈ BWB : f.źródło ≠ ∅
    source      text NOT NULL CHECK (length(source) > 0),
    source_type text NOT NULL CHECK (source_type IN ('kurs', 'zewnętrzny')),
    status      text NOT NULL DEFAULT 'zaakceptowany' CHECK (status IN ('zaakceptowany', 'wycofany')),
    topics      jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(topics) = 'array'),
    related     jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(related) = 'array'),
    difficulty  integer NOT NULL DEFAULT 3 CHECK (difficulty BETWEEN 1 AND 5),
    -- Untyped on purpose: the dimension follows the embeddings model, not the
    -- schema. A cosine (hnsw) index needs a fixed dimension, so the runner
    -- builds it as an expression index once EMBEDDING_DIMS is known; see
    -- agentic_tutor/kb/migrate.py. All stored embeddings must share one
    -- dimension (bwb_fragments_embedding_dims trigger).
    embedding   vector,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- Lookup by subject: listing, counting and keyword search filter on status;
-- has_source() looks a source up inside one subject.
CREATE INDEX IF NOT EXISTS bwb_fragments_subject_status_idx
    ON bwb_fragments (subject, status);
CREATE INDEX IF NOT EXISTS bwb_fragments_subject_source_idx
    ON bwb_fragments (subject, source);

-- ---------------------------------------------------------------------------
-- Verdict register (Rejestr werdyktów): append-only log of the Reviewer's
-- verdicts. The Researcher reads it to skip materials rejected earlier.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS verdict_register (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    subject       text NOT NULL,
    material_key  text NOT NULL,
    verdict       text NOT NULL CHECK (verdict IN ('zaakceptowany', 'wymaga uzupełnienia', 'odrzucony')),
    -- werdykt ≠ zaakceptowany ⇒ uzasadnienie ≠ ∅
    justification text NOT NULL DEFAULT '' CHECK (verdict = 'zaakceptowany' OR length(justification) > 0),
    created_at    timestamptz NOT NULL DEFAULT now()
);

-- Rejected-material lookup for one subject.
CREATE INDEX IF NOT EXISTS verdict_register_subject_key_idx
    ON verdict_register (subject, material_key);

-- ---------------------------------------------------------------------------
-- Defence in depth (mirrors the SQLite trigger, and goes a little further).
-- ---------------------------------------------------------------------------

-- Blocks the statement that fired the trigger. The SQLSTATE class 23 makes the
-- violation surface as psycopg.errors.IntegrityError.
CREATE OR REPLACE FUNCTION kb_reject_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is append-only: % is not allowed', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$;

-- BWB is append-only: no DELETE, no TRUNCATE.
DROP TRIGGER IF EXISTS bwb_fragments_no_delete ON bwb_fragments;
CREATE TRIGGER bwb_fragments_no_delete BEFORE DELETE ON bwb_fragments
    FOR EACH ROW EXECUTE FUNCTION kb_reject_mutation();

DROP TRIGGER IF EXISTS bwb_fragments_no_truncate ON bwb_fragments;
CREATE TRIGGER bwb_fragments_no_truncate BEFORE TRUNCATE ON bwb_fragments
    FOR EACH STATEMENT EXECUTE FUNCTION kb_reject_mutation();

-- ZmianaStatusuFragmentu: the only statement that may touch ``status`` is
-- zaakceptowany -> wycofany. Every other UPDATE OF status is rejected.
CREATE OR REPLACE FUNCTION bwb_fragments_guard_status() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION
        'BWB fragment status may only change zaakceptowany -> wycofany (fragment %: % -> %)',
        OLD.id, OLD.status, NEW.status
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$;

DROP TRIGGER IF EXISTS bwb_fragments_status_guard ON bwb_fragments;
CREATE TRIGGER bwb_fragments_status_guard BEFORE UPDATE OF status ON bwb_fragments
    FOR EACH ROW
    WHEN (OLD.status <> 'zaakceptowany' OR NEW.status <> 'wycofany')
    EXECUTE FUNCTION bwb_fragments_guard_status();

-- The verified fragment itself is immutable: changing its subject would shrink
-- that subject's BWB, changing its content would bypass the Reviewer, and
-- changing its id would break references (related, verdicts).
CREATE OR REPLACE FUNCTION bwb_fragments_guard_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION
        'BWB fragment % is immutable: only status, embedding, topics, related and difficulty may change',
        OLD.id
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$;

DROP TRIGGER IF EXISTS bwb_fragments_immutable ON bwb_fragments;
CREATE TRIGGER bwb_fragments_immutable BEFORE UPDATE ON bwb_fragments
    FOR EACH ROW
    WHEN ((OLD.id, OLD.subject, OLD.content, OLD.source, OLD.source_type, OLD.created_at)
          IS DISTINCT FROM
          (NEW.id, NEW.subject, NEW.content, NEW.source, NEW.source_type, NEW.created_at))
    EXECUTE FUNCTION bwb_fragments_guard_immutable();

-- All embeddings share the dimension of the first stored one; a second
-- dimension would break cosine distance between fragments.
CREATE OR REPLACE FUNCTION bwb_fragments_guard_embedding_dims() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    stored_dims integer;
BEGIN
    SELECT vector_dims(embedding) INTO stored_dims
    FROM bwb_fragments
    WHERE embedding IS NOT NULL
    LIMIT 1;
    IF stored_dims IS NOT NULL AND stored_dims <> vector_dims(NEW.embedding) THEN
        RAISE EXCEPTION 'BWB embeddings must have % dimensions, got %', stored_dims, vector_dims(NEW.embedding)
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS bwb_fragments_embedding_dims ON bwb_fragments;
CREATE TRIGGER bwb_fragments_embedding_dims
    BEFORE INSERT OR UPDATE OF embedding ON bwb_fragments
    FOR EACH ROW
    WHEN (NEW.embedding IS NOT NULL)
    EXECUTE FUNCTION bwb_fragments_guard_embedding_dims();

-- The verdict register is append-only: no UPDATE, no DELETE, no TRUNCATE.
DROP TRIGGER IF EXISTS verdict_register_no_update ON verdict_register;
CREATE TRIGGER verdict_register_no_update BEFORE UPDATE ON verdict_register
    FOR EACH ROW EXECUTE FUNCTION kb_reject_mutation();

DROP TRIGGER IF EXISTS verdict_register_no_delete ON verdict_register;
CREATE TRIGGER verdict_register_no_delete BEFORE DELETE ON verdict_register
    FOR EACH ROW EXECUTE FUNCTION kb_reject_mutation();

DROP TRIGGER IF EXISTS verdict_register_no_truncate ON verdict_register;
CREATE TRIGGER verdict_register_no_truncate BEFORE TRUNCATE ON verdict_register
    FOR EACH STATEMENT EXECUTE FUNCTION kb_reject_mutation();
