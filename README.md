# agentic-tutor

A multi-agent system that supports self-study for technical students. It
implements the design in [`docs/AASD_ZIN2.pdf`](docs/AASD_ZIN2.pdf) (Raport B: Gaia + BPMN + FIPA)
with **LangGraph**, following the patterns of the course demos in [`examples/`](examples/).

The student gives a learning goal and course materials. A **Researcher** finds
external materials, and an independent **Reviewer** verifies every material
before it enters the persistent subject knowledge base (BWB). The student then
learns either with a **Tutor** (diagnostic interview → knowledge gaps → steps +
control questions) or in **question mode**. Every answer is *grounded* only in
accepted BWB fragments, with sources.

The Reviewer rejects external materials that explain nothing (exercises without
solutions, menus, adverts) and checks their calculations with SymPy. The Tutor
teaches with worked examples and tasks to calculate, not just theory.

```
AgentStudenta ── StartSesji ──► Nadzorca (LOKAJ, deterministic)
                                  │ ZlecenieUzupełnieniaBazy
                                  ▼
                 Researcher (BADACZ) ── PrzekazanieMateriałów ──► Reviewer (RECENZENT, 1/subject)
                                  │                                   │ only writer
                                  │ WybórTrybu                        ▼
                 TUT: Diagnostyk ──► Tutor/NAUCZYCIEL          BWB + verdict registry (SQLite)
                 MUT: Tutor/MENTOR                                    ▲ read-only
                                  └──────────── grounding ────────────┘
```

## Quick start

```bash
uv sync                      # Python ≥ 3.11; add --extra docs for PDF materials
cp .env.example .env         # point to any OpenAI-compatible endpoint (LM Studio by default)
uv run pytest                # no LLM needed (deterministic fake); database tests need TEST_DATABASE_URL

uv run agentic-tutor run --trace                       # new session, prints FIPA-ACL transcript
uv run agentic-tutor run --continue                    # continued session (reuses BWB and goal)
uv run agentic-tutor kb                                # inspect BWB and the verdict registry
uv run agentic-tutor graph                             # Mermaid diagram of the session graph
```

Example materials: `examples/materials/wyklad_residua.md`. The demo search catalog
covers the subject *Analiza zespolona* (`src/agentic_tutor/data/catalog/`). The Researcher
uses web search (Tavily or Brave, chosen with `SEARCH_PROVIDER` and the matching API key)
when one is configured, otherwise this catalog. Course materials can be TXT, MD, PDF, PPTX
or HTML.
During a session, `/koniec` ends it (neutral) and `/zglos <fragment_id> <opis>` reports
an inconsistency to the Reviewer.

### Web interface

```bash
uv run agentic-tutor-web          # backend: API + WebSocket on http://127.0.0.1:8000
cd web && npm install && npm run dev   # frontend with hot reload on http://localhost:5173 (proxies /api)
```

The page runs a whole session on the actors: a subject and a goal, course files (TXT, MD, PDF, PPTX,
HTML), the choice between guided learning and questions, steps with their sources, gaps and reports of
errors. It remembers the goals of every subject learned on it; a subject started with the command line
is not on its list until it has a goal there. `cd web && npm run build` writes `web/dist`,
which the backend then serves at http://127.0.0.1:8000/. Message protocol: [`web/README.md`](web/README.md).

### Prototype

`uv run python -m prototype` runs one complete TUT session (Report B happy path) on the actor
runtime, with a deterministic stand-in for the LLM and a scripted student. Every message is
printed in FIPA-ACL string form, followed by the message log table, the final session state and
one check per success criterion. The exit code is 0 only when all checks pass. `--quiet` prints
the table only. No LLM endpoint, database or UI is needed.

The log checked against chapters 5 and 11 of Report B: [`docs/prototype-verification.md`](docs/prototype-verification.md).

### Database

Storage still uses SQLite; the PostgreSQL + pgvector container is only the
infrastructure for the migration and is not used by the application yet.

```bash
docker compose up -d --wait         # start the database and wait until it is healthy
docker compose exec db psql -U tutor -d agentic_tutor   # connect (defaults from .env.example)
docker compose stop                 # stop it, data is kept
docker compose down -v              # remove the container and reset the data
```

Credentials, database name and host port come from `.env` (`POSTGRES_USER`,
`POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_PORT`); applications connect
with `DATABASE_URL`.

The migration runner reads `DATABASE_URL` from the environment and falls back to the
value of `.env.example` (`postgresql+psycopg://tutor:tutor@localhost:5432/agentic_tutor`):

```bash
uv run python -m agentic_tutor.kb.migrate status          # applied / pending migrations
uv run python -m agentic_tutor.kb.migrate up              # apply pending migrations
uv run python -m agentic_tutor.kb.migrate up --dims 256   # also create the cosine index
```

`--dims N` (or `EMBEDDING_DIMS`) is optional: it creates the hnsw cosine index for an
embeddings model of that dimension; without it every query still works with exact scans.
The database tests are marked `pg` and are skipped unless `TEST_DATABASE_URL` is set:

```bash
TEST_DATABASE_URL=postgresql://tutor:tutor@localhost:5432/agentic_tutor uv run pytest -m pg
```

## Layout

```
src/agentic_tutor/
  acl.py              FIPA-ACL envelope, performatives, the 19 Gaia protocols
  ontology.py         domain types = resources of the environment model
  config.py           settings from env vars
  llm.py              LLM protocol + LangChain/OpenAI-compatible adapter
  runtime.py          wires the agents of one session, starts them as actors
  orchestrator/        actor runtime: mailboxes, message router, supervision tree
  agents/             supervisor, researcher, reviewer, diagnostician, tutor (rules, and *_actor.py)
  graph/              LangGraph state + session graph (BPMN processes)
  storage/            BWB + verdict registry (SQLite, append-only), session state of the Nadzorca
  kb/                 pgvector schema, SQL migrations, PostgreSQL repository
  tools/              web search, PDF / PPTX / HTML parsers, chunking, embeddings, SymPy checks
  api/                FastAPI: sessions over WebSocket (AgentStudenta), uploads, subjects, materials
  prototype.py        one scripted TUT session on the actor runtime
  cli.py              AgentStudenta (terminal UI)
web/                  React (Vite) app: the tutoring interface
tests/                fake LLM + scripted student; safety properties and full sessions
examples/             course demos (sequential, retry loop, parallel fan-out)
docs/                 Report B, plan, design → code traceability map, prototype verification
docker-compose.yml    PostgreSQL + pgvector
.github/              CI (lint, tests, database tests, web tests and build)
```

**Read [`docs/design.md`](docs/design.md)** for how each Gaia/BPMN/FIPA model maps
onto the code, which safety properties are enforced in code, and the
implementation decisions the report leaves open.

## Principles carried over from the demos

* The LLM produces *content* (verdicts, questions, explanations). *Decisions* with
  safety properties (attempt counter, BWB writes, routing, closing the session) are made in code.
* Small local models are unreliable with JSON: `ChatLLM.ask_structured` tries
  structured output and falls back to JSON extraction; Qwen `<think>` blocks are stripped.
* Every agent depends on the `LLM` protocol, so tests inject a fake and the
  Reviewer can run on a different model (`REVIEWER_MODEL_NAME`).
