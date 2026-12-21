# AASD Tutor — Implementation Plan

Project: multi-agent tutor system supporting self-study of technical students (AASD course project).
Team: Kalina Białek (KB), Michał Gocławski (MG), Adam Mielewski (AM), Adrian Zalewski (AZ).
Start: Wednesday, 2 December 2026. Deadline: Wednesday, 23 December 2026.
Basis: Report A (problem identification, architecture, technology stack) and the final Report B (Gaia + BPMN + FIPA design: 6 agent types, 7 roles, 19 interaction protocols, 28 organizational rules). This plan implements exactly that design; it introduces nothing new.

## Division of work

- Kalina Białek (KB): infrastructure (repository, CI, actor runtime, FIPA-ACL envelope) and the Nadzorca agent.
- Michał Gocławski (MG): Researcher agent and the tool layer (web search, PDF / PPTX / HTML parsers, chunking, embeddings).
- Adam Mielewski (AM): Reviewer agent and the knowledge base (pgvector schema, verdict register, withdrawal flow, SymPy / Docker computational checks).
- Adrian Zalewski (AZ): Diagnostyk and Tutor agents plus the web interface (FastAPI gateway, WebSocket, React UI).

## The 1.5-hour prototype (Week 1)

Purpose: prove the message flow end to end before any real LLM call is wired in.

Scope: a single entry point (`python -m prototype`) that uses the real actor runtime and the real FIPA-ACL envelope, but replaces every LLM call with a deterministic stub. It runs one complete happy-path session in TUT mode: StartSesji, ZlecenieUzupełnieniaBazy, ProśbaOMateriały / PrzekazanieCeluiMateriałów, PrzekazanieMateriałów / Werdykt (accepted), WynikUzupełnienia, WybórTrybu, ZlecenieDiagnozy, WywiadDiagnostyczny, PrzekazanieListyLuk, KrokNauki, KontrolaZrozumienia, ZgłoszenieOpanowaniaZakresu, ZamknięcieSesji. Every message is logged with its FIPA-ACL fields so the flow can be checked against chapters 5 and 11 of Report B.

Success criteria: the session ends with success; the accepted fragment lands in the (in-memory) knowledge base; the log shows the protocol exchanges.

Timebox: 90 minutes, one person drives, the other three follow; no database and no UI in the prototype.

## Week-by-week plan

### Week 1 (2–8 Dec): foundations and setup

- [x] Public repo aasd-tutor: docs/, src/orchestrator/, src/agents/, src/tools/, src/kb/, web/, tests/, CI on pull requests (KB)
  - Note: the modules live under `src/agentic_tutor/` (`orchestrator/`, `agents/`, `tools/`, `kb/`, `api/`); `web/` is at the repository root.
- [x] docker-compose with PostgreSQL + pgvector, .env template, README (KB)
- [x] Actor runtime: asyncio mailboxes, message router, supervision tree (KB)
- [x] FIPA-ACL message schema: performative, protocol, conversation-id, reply-with / in-reply-to, ontology, language (KB)
- [x] BWB and verdict-register database schema with migrations (AM)
- [x] Tool layer: search API client, PDF / PPTX / HTML parser, chunking and embeddings (MG)
- [x] FastAPI + WebSocket skeleton and React (Vite) app with file upload (AZ)
- [x] 1.5 h prototype block: prototype.py runs the full TUT happy path with a stubbed LLM and logs every message (all)
- [x] Logged FIPA-ACL messages verified against Report B chapters 5 and 11 (all)
  - Result: [`prototype-verification.md`](prototype-verification.md) (30 of 32 messages conform; 1 open point and 1 addition for the team to confirm, 1 deviation fixed).

### Week 2 (9–15 Dec): implement the six agent types

- [x] Nadzorca: state machine per the 28 rules, routing, exactly-once session close, ZamknięcieSesji broadcast, durable session state (KB)
- [x] Researcher: candidate list, PrzekazanieMateriałów / Werdykt loop, attempt counter (max 3, external materials only), WynikUzupełnienia (MG)
- [x] Reviewer: three verdicts with justifications, BWB writes, verdict register, withdrawal on ZgłoszenieNiespójności, SymPy sandbox check (AM)
- [x] Diagnostyk: diagnostic interview, gap list, BWB coverage check, pre-emptive fill requests (AZ)
- [x] Tutor: NAUCZYCIEL step loop and MENTOR Q&A, grounding with sources only from accepted fragments (AZ)
- [ ] Web UI: session flow, mode choice, chat view, gap-message display (AZ)

### Week 3 (16–22 Dec): integration, tests, verification, docs

- [ ] End-to-end integration of all agents over WebSocket (all)
- [ ] Unit tests for the 19 protocols, BWB monotonicity, attempt counter (AM, MG)
- [ ] FIPA conformance check against Report B chapter 11; Nadzorca restart test (KB)
- [ ] UI error paths: gap message, failed initial fill, neutral end; demo script (AZ)
- [ ] Concierge dry run per Report A (group A vs group B), record timings (all)
- [ ] Docs: README, architecture notes, protocol reference; code freeze and regression on 22 Dec (KB, all)

### 23 Dec (Wednesday): submission

- [ ] Final package: repository link, demo recording, report; submit before the deadline (all)

