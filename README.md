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
uv run pytest                # 23 tests, no LLM needed (deterministic fake)

uv run agentic-tutor run --trace                       # new session, prints FIPA-ACL transcript
uv run agentic-tutor run --continue                    # continued session (reuses BWB and goal)
uv run agentic-tutor kb                                # inspect BWB and the verdict registry
uv run agentic-tutor graph                             # Mermaid diagram of the session graph
```

Example materials: `examples/materials/wyklad_residua.md`. The demo search catalog
covers the subject *Analiza zespolona* (`src/agentic_tutor/data/catalog/`).
During a session, `/koniec` ends it (neutral) and `/zglos <fragment_id> <opis>` reports
an inconsistency to the Reviewer.

### Web interface

```bash
uv run agentic-tutor-web          # backend: API + WebSocket on http://127.0.0.1:8000
cd web && npm install && npm run dev   # frontend with hot reload on http://localhost:5173 (proxies /api)
```

The page lets you upload course materials (TXT, MD, PDF, PPTX, HTML) and holds an empty tutor session
chat — the agents are connected to it in Week 2. `cd web && npm run build` writes `web/dist`,
which the backend then serves at http://127.0.0.1:8000/. Message protocol: [`web/README.md`](web/README.md).

### Database

Storage still uses SQLite; the PostgreSQL + pgvector container is only the
infrastructure for the migration and is not used by the code yet.

```bash
docker compose up -d --wait         # start the database and wait until it is healthy
docker compose exec db psql -U tutor -d agentic_tutor   # connect (defaults from .env.example)
docker compose stop                 # stop it, data is kept
docker compose down -v              # remove the container and reset the data
```

Credentials, database name and host port come from `.env` (`POSTGRES_USER`,
`POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_PORT`); applications connect
with `DATABASE_URL`.

## Layout

```
src/agentic_tutor/
  acl.py              FIPA-ACL envelope, performatives, the 19 Gaia protocols
  ontology.py         domain types = resources of the environment model
  config.py           settings from env vars
  llm.py              LLM protocol + LangChain/OpenAI-compatible adapter
  runtime.py          wires the agents of one session
  agents/             supervisor, researcher, reviewer, diagnostician, tutor
  graph/              LangGraph state + session graph (BPMN processes)
  storage/            BWB + verdict registry (SQLite, append-only)
  tools/              material search (static catalog stub), document parser
  cli.py              AgentStudenta (terminal UI)
tests/                fake LLM + scripted student; safety properties and full sessions
examples/             course demos (sequential, retry loop, parallel fan-out)
docs/                 Report B and the design → code traceability map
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
