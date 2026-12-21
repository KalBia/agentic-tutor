# Design → code traceability

Source of truth: [`AASD_ZIN2.pdf`](AASD_ZIN2.pdf) — *Raport B: Projektowanie systemu
agentowego* (Gaia + BPMN + FIPA). This page maps every model of the report onto
the code base, and lists the implementation decisions the report leaves open.

## Agent model (§8) → `src/agentic_tutor/agents/`

| Agent type (report) | Roles | Instances | Module | LLM |
|---|---|---|---|---|
| AgentStudenta | STUDENT | 1 / session | `cli.py` (human interface) | — |
| Nadzorca | LOKAJ | 1 / session | `agents/supervisor.py` | none — deterministic automaton (§10.2) |
| Researcher | BADACZ | 1 / session | `agents/researcher.py`, as an actor `agents/researcher_actor.py` | material revision |
| Reviewer | RECENZENT | **1 / subject**, shared | `agents/reviewer.py` | verification (`REVIEWER_MODEL_NAME` may differ, §10.2) |
| Diagnostyk | DIAGNOSTYK | 0..1 / session | `agents/diagnostician.py` | questions, analysis, gap list |
| Tutor | NAUCZYCIEL + MENTOR | 0..1 / session | `agents/tutor.py` | learning steps, decisions, answers |

`runtime.build_session_agents()` wires one session; pass an existing
`ReviewerAgent` to share it between concurrent sessions of a subject (D4).

## Environment model (§3) → `ontology.py`, `storage/knowledge_base.py`, graph state

| Resource | Where |
|---|---|
| BWB, Rejestr werdyktów | SQLite per subject (`TUTOR_DATA_DIR/<subject>.sqlite`); write access only via `KnowledgeBaseWriter`, held by the Reviewer. The PostgreSQL + pgvector twin (`kb/`, same safety rules enforced by the database) is not used by the agents yet |
| Stan sesji | `SessionState` (supervisor.py) — safety of LOKAJ enforced in `set_mode()` / `close()` |
| Licznik prób, lista kandydatów | `SupplementCycle` in `agents/researcher.py`, one object per order or request (D3) |
| Lista luk, Krok nauki, Pytanie/Odpowiedź diagnostyczna | `SessionGraphState` (`graph/state.py`) |
| Cel nauki | graph state; also remembered per subject so a *continued* session can reuse it |
| Materiały niezweryfikowane | `Material`, never stored unless accepted |

## Interaction model (§5) and FIPA (§11) → `acl.py`

* `GaiaProtocol` enumerates the 19 exchanges; `Performative` / `InteractionProtocol`
  the FIPA-ACL acts and protocols; `ACLMessage` is the envelope of §11.2
  (`conversation-id`, `reply-with`, `in-reply-to`, `ontology = bwb-nauka-v1`, JSON content).
* Every message is appended to `state["transcript"]`; `agentic-tutor run --trace` prints it.
  Tests assert the ordering against the choreography (Fig. 11).
* The prototype's message log was checked message by message against chapters 5 and 11 of
  the report: [`prototype-verification.md`](prototype-verification.md) lists the open
  points (one deviation, decision 8 below).

## Actor runtime and infrastructure → `orchestrator/`, `kb/`, `tools/`, `api/`, `web/`

| Piece | Where |
|---|---|
| Actor runtime: asyncio mailboxes, message router, supervision tree | `orchestrator/` (`mailbox.py`, `router.py`, `actor.py`, `supervision.py`) |
| Week 1 prototype: the TUT happy path as messages between actors | `prototype.py` (`python -m prototype`) |
| PostgreSQL BWB + verdict register: schema, SQL migrations, repository | `kb/` (`migrations/`, `migrate.py`, `repository.py`) |
| Web search (Tavily / Brave, offline catalog fallback), PDF / PPTX / HTML parsers, chunking, embeddings | `tools/` (`web_search.py`, `parsers.py`, `chunking.py`, `embeddings.py`) |
| FastAPI skeleton (health, file upload, WebSocket) and the React (Vite) upload + chat page | `api/`, `web/`; no agent is attached yet |

## BPMN processes (§10) → `graph/session.py`

One LangGraph run = one session. Node names are `<pool>_<activity>`:

| BPMN pool / subprocess | Nodes |
|---|---|
| Nadzorca — „Przygotowanie sesji”, closing sequence | `supervisor_start`, `supervisor_choose_mode`, `supervisor_close` |
| Researcher — „Cykl uzupełniania” | `researcher_materials`, `researcher_initial_cycle`; point requests call `ResearcherAgent.handle_request()` |
| Diagnostyk — „Diagnoza” | `diagnostician_prepare`, `diagnostician_interview` (loop „Kolejne pytanie?”), `diagnostician_gaps` (loop „Są niesprawdzone luki?”) |
| Tutor — „Nauczanie krok po kroku” | `teacher_next` (loop „Są otwarte luki?”), `teacher_check` |
| Tutor — „Odpowiadanie na pytania” | `mentor` (loop; ends only via ZamknięcieSesji) |
| Interrupting boundary event ZamknięcieSesji | any node that talks to the student routes `StudentReply(kind="end")` to `supervisor_close` |

Messages to the human are delivered with LangGraph `interrupt()`; every node
interrupts at most once and *at its top*, so resuming never repeats an LLM call.

## Safety properties enforced in code (not left to the LLM)

| Property | Enforced in |
|---|---|
| Session ends exactly once; sukces ⇒ TUT; porażka ⇒ tryb = brak | `SessionState.close()` |
| Only the Reviewer writes BWB; fragments never deleted; accepted → withdrawn only | `KnowledgeBaseWriter`, SQLite trigger |
| werdykt ≠ zaakceptowany ⇒ uzasadnienie ≠ ∅ | `ReviewerAgent._verify_external`, `record_verdict` |
| Course material: accept/reject only; reject only for "brak związku" / "nieczytelny" | `ReviewerAgent._verify_course` |
| 0 ≤ licznikPrób ≤ 3; counts only external non-accepted verdicts; rejected materials never resent; point request stops at first acceptance | `ResearcherAgent.select_candidates()` (rejected materials) and `SupplementCycle` (the rest), used by both `ResearcherAgent.run_cycle()` and `ResearcherActor`; `Settings` refuses `MAX_ATTEMPTS` outside 1..3 |
| Grounding: step/answer sources ⊆ accepted BWB fragments, ≠ ∅ | `TutorAgent` sets `sources` from the fragments it was given; withdrawn fragments filtered out |
| Failed gap/question supplement does not end the session (D1) | `teacher_next`, `mentor` |

## Implementation decisions not covered by the report (to confirm with the team)

1. **Step limit per gap.** The report bounds supplement cycles but not the
   repeat/deepen loop of NAUCZYCIEL. To guarantee termination, after
   `MAX_STEPS_PER_GAP` steps without mastery the gap is marked *niepokryta* and
   the student gets KomunikatLuki. Alternative: keep it open until the student ends the session.
2. **Feedback after a control answer** is sent as an `inform` in the
   KontrolaZrozumienia conversation; the interaction model has no separate message for it.
   The prototype does not send it yet: the Tutor keeps the decision to itself.
3. **Inconsistency reports** (ZgłoszenieNiespójności) bypass the session graph:
   AgentStudenta talks directly to the per-subject Reviewer (`cli.report_inconsistency`),
   which matches the asynchronous, cross-session nature of PRZEGLĄD.
4. **Coverage** (`pokrycie(l, BWB)`) is a keyword-overlap score with threshold
   `coverage_min_score`. Replace with embeddings / a vector index.
5. **Already-known sources** are skipped by the Researcher, in addition to
   registry rejections, so accepted materials are not re-verified (§9.1). A course file is
   known only when its content is the same too, because its source is just a file name. Course
   materials have an id derived from source and content, so a rejected file is recognised in
   later sessions; as the registry is kept per subject, it is then skipped for every goal.
6. **In-process agents.** Agents are Python objects exchanging `ACLMessage`s
   synchronously inside one LangGraph run; there is no message bus. Moving to a
   FIPA platform (e.g. SPADE) means turning each `handle_*` method into a behaviour.
   Since Week 1 the actor runtime exists in `orchestrator/`: each agent is an actor with
   a mailbox, a router delivers the `ACLMessage`s and a supervision tree restarts failed
   actors. `python -m prototype` runs the TUT happy path on it with a stubbed LLM. The CLI
   session (`agentic-tutor run`) still runs in-process through LangGraph; moving it onto
   the runtime is Week 2 work.
7. **Persistence of the session itself** uses an in-memory checkpointer; the
   Supervisor-restart requirement (§9.1) needs a persistent saver (`langgraph-checkpoint-sqlite`).
8. **ProśbaOMateriały runs in the conversation of the ZlecenieUzupełnieniaBazy order.** The
   Researcher asks the student for the goal and materials with the order's
   `conversation-id` instead of opening its own conversation, which ties the request to the
   order but makes one conversation-id cover two protocols and three agents. It is the one
   deviation of the prototype's log from Report B (chapter 11.2); to confirm with the team.
9. **An initial order also succeeds when BWB already covers the goal** (`already_covered` in
   WynikUzupełnienia, no new fragments). The report allows success only after an acceptance in
   the current cycle, but known materials are not verified again (decision 5), so every new
   session of a well covered subject would end with porażka, against D4 and §9.1. Coverage is
   the keyword score of decision 4, so a related goal may count as covered; the session then
   goes on and the gaps are reported one by one. Point requests follow the report. To confirm
   with the team.
10. **A verification that could not be done is not an attempt.** A model error, or `refuse` /
   `failure` from the Reviewer, drops the material without raising licznikPrób (D3: an attempt
   ends with a verdict). Three such failures in a row, or a Reviewer that does not answer, end
   the cycle; `error` in WynikUzupełnienia names the cause.

## TODO

Done in Week 1: web search (`tools/web_search.py`, static catalog as the offline fallback),
PPTX / HTML parsing (`tools/parsers.py`) and the web UI skeleton (`api/`, `web/`).

Still open:

* Reviewer: calculation tool (Python + SymPy) to check derivations (§10.2).
* Diagnostyk: use archival exam tasks from BWB as a diagnostic task bank.
* Wire the agents to the WebSocket; the web UI (`web/`, §10.2) as an alternative AgentStudenta.
* Move storage from SQLite to the PostgreSQL schema in `kb/` (repository exists, agents do not use it).
