# Design → code traceability

Source of truth: [`AASD_ZIN2.pdf`](AASD_ZIN2.pdf) — *Raport B: Projektowanie systemu
agentowego* (Gaia + BPMN + FIPA). This page maps every model of the report onto
the code base, and lists the implementation decisions the report leaves open.

## Agent model (§8) → `src/agentic_tutor/agents/`

| Agent type (report) | Roles | Instances | Module | LLM |
|---|---|---|---|---|
| AgentStudenta | STUDENT | 1 / session | `api/student.py` with `web/` (actor), `cli.py` (LangGraph session) | — |
| Nadzorca | LOKAJ | 1 / session | `agents/supervisor.py`, as an actor `agents/supervisor_actor.py` | none — deterministic automaton (§10.2) |
| Researcher | BADACZ | 1 / session | `agents/researcher.py`, as an actor `agents/researcher_actor.py` | material revision |
| Reviewer | RECENZENT | **1 / subject**, shared | `agents/reviewer.py`, as an actor `agents/reviewer_actor.py` | verification (`REVIEWER_MODEL_NAME` may differ, §10.2); calculations are checked with SymPy |
| Diagnostyk | DIAGNOSTYK | 0..1 / session | `agents/diagnostician.py`, as an actor `agents/diagnostician_actor.py` | questions, analysis, gap list |
| Tutor | NAUCZYCIEL + MENTOR | 0..1 / session | `agents/tutor.py`, as an actor `agents/tutor_actor.py` | learning steps, decisions, answers; calculations of a step are checked with SymPy |

`runtime.build_session_agents()` wires one session; pass an existing
`ReviewerAgent` to share it between concurrent sessions of a subject (D4). The agents hold the
rules and the activities; two runtimes call them: the LangGraph session (used by the CLI) and
the actors. `runtime.spawn_session()` starts the actors of a session. The Researcher, the
Diagnostyk and the Tutor share the base `agents/session_actor.py` (work in the background,
retries of model calls, closing).

## Environment model (§3) → `ontology.py`, `storage/knowledge_base.py`, graph state

| Resource | Where |
|---|---|
| BWB, Rejestr werdyktów | SQLite per subject (`TUTOR_DATA_DIR/<subject>.sqlite`); write access only via `KnowledgeBaseWriter`, held by the Reviewer. The PostgreSQL + pgvector twin (`kb/`, same safety rules enforced by the database) is not used by the agents yet |
| Stan sesji | `SessionState` (supervisor.py) — safety of LOKAJ enforced in `set_mode()` / `close()`; the Nadzorca actor saves it at every step in `storage/sessions.py` (§9.1) |
| Licznik prób, lista kandydatów | `SupplementCycle` in `agents/researcher.py`, one object per order or request (D3) |
| Lista luk | `TeachingPlan` in `agents/tutor.py`: the rules of KROK*, used by both runtimes |
| Krok nauki, Pytanie/Odpowiedź diagnostyczna | `SessionGraphState` (`graph/state.py`), or local to the actor |
| Cel nauki | graph state, or one `LearningGoal` per session shared by the Researcher (writes) and the Diagnostyk (reads); also remembered per subject so a *continued* session can reuse it |
| Materiały niezweryfikowane | `Material`, never stored unless accepted |

## Interaction model (§5) and FIPA (§11) → `acl.py`

* `GaiaProtocol` enumerates the 19 exchanges; `Performative` / `InteractionProtocol`
  the FIPA-ACL acts and protocols; `ACLMessage` is the envelope of §11.2
  (`conversation-id`, `reply-with`, `in-reply-to`, `ontology = bwb-nauka-v1`, JSON content).
* Every message is appended to `state["transcript"]`; `agentic-tutor run --trace` prints it.
  Tests assert the ordering against the choreography (Fig. 11).
* The prototype's message log was checked message by message against chapters 5 and 11 of
  the report: [`prototype-verification.md`](prototype-verification.md) lists the open
  points (one deviation, decision 8 below, and one addition, decision 2).

## Actor runtime and infrastructure → `orchestrator/`, `kb/`, `tools/`, `api/`, `web/`

| Piece | Where |
|---|---|
| Actor runtime: asyncio mailboxes, message router, supervision tree | `orchestrator/` (`mailbox.py`, `router.py`, `actor.py`, `supervision.py`) |
| Week 1 prototype: the TUT happy path as messages between actors | `prototype.py` (`python -m prototype`) |
| PostgreSQL BWB + verdict register: schema, SQL migrations, repository | `kb/` (`migrations/`, `migrate.py`, `repository.py`) |
| Calculation checks: own parser of a small expression language, SymPy in a child process with limits | `tools/calculations.py`, `tools/calculation_worker.py` |
| Web search (Tavily / Brave, offline catalog fallback), PDF / PPTX / HTML parsers, chunking, embeddings | `tools/` (`web_search.py`, `parsers.py`, `chunking.py`, `embeddings.py`) |
| Sessions of the web page: one actor system, one WebSocket per session, uploads, lists of subjects and materials | `api/`, `web/` |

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
| Session ends exactly once; sukces ⇒ TUT; porażka ⇒ tryb = brak | `SessionState.close()`; after a crash of the actor the saved state is used |
| Only the Reviewer writes BWB; fragments never deleted; accepted → withdrawn only | `KnowledgeBaseWriter`, SQLite trigger |
| werdykt ≠ zaakceptowany ⇒ uzasadnienie ≠ ∅ | `ReviewerAgent._assess_external`, `record_verdict` |
| Course material: accept/reject only; reject only for "brak związku" / "nieczytelny" | `ReviewerAgent._assess_course` |
| 0 ≤ licznikPrób ≤ 3; counts only external non-accepted verdicts; rejected materials never resent; point request stops at first acceptance | `ResearcherAgent.select_candidates()` (rejected materials) and `SupplementCycle` (the rest), used by both `ResearcherAgent.run_cycle()` and `ResearcherActor`; `Settings` refuses `MAX_ATTEMPTS` outside 1..3 |
| An external material that explains nothing (exercises without solutions, menus, adverts) is rejected | `ReviewerAgent._assess_external`; such pages are tried last, because three rejections end a search (`WebMaterialSearch`) |
| A material with a refuted calculation is not accepted | `ReviewerAgent._assess_external`; course materials are not checked (rule 7) |
| Withdrawal is final: the same material is not accepted again | `ReviewerAgent.is_withdrawn()` |
| Grounding: step/answer sources ⊆ accepted BWB fragments, ≠ ∅ | `TutorAgent` sets `sources` from the fragments it was given; withdrawn fragments filtered out, also when withdrawn while the model was writing (`TutorActor`) |
| Failed gap/question supplement does not end the session (D1) | `TeachingPlan`, `mentor`, `TutorActor` |

## Implementation decisions not covered by the report (to confirm with the team)

1. **Step limit per gap.** The report bounds supplement cycles but not the
   repeat/deepen loop of NAUCZYCIEL. To guarantee termination, after
   `MAX_STEPS_PER_GAP` steps without mastery the gap is marked *niepokryta* and
   the student gets KomunikatLuki. Alternative: keep it open until the student ends the session.
2. **Feedback after a control answer** is sent as an `inform` in the
   KontrolaZrozumienia conversation; the interaction model has no separate message for it.
   It goes from the Tutor to the student and answers nothing, so it has no `in-reply-to`.
3. **Inconsistency reports** (ZgłoszenieNiespójności) bypass the session graph:
   AgentStudenta talks directly to the per-subject Reviewer (`cli.report_inconsistency`),
   which matches the asynchronous, cross-session nature of PRZEGLĄD.
4. **Coverage** (`pokrycie(l, BWB)`) is a keyword-overlap score with threshold
   `coverage_min_score`. Replace with embeddings / a vector index.
5. **Already-known sources** are skipped by the Researcher, in addition to
   registry rejections, so accepted materials are not re-verified (§9.1). A course file is
   known only when its content is the same too, because its source is just a file name. Course
   materials have an id derived from source and content, so a rejected file is recognised in
   later sessions. An unreadable one is skipped for every goal of the subject, one unrelated to the
   goal only for the same goal (its registry key contains the goal).
6. **In-process agents.** Agents are Python objects exchanging `ACLMessage`s
   synchronously inside one LangGraph run; there is no message bus. Moving to a
   FIPA platform (e.g. SPADE) means turning each `handle_*` method into a behaviour.
   Since Week 1 the actor runtime exists in `orchestrator/`: each agent is an actor with
   a mailbox, a router delivers the `ACLMessage`s and a supervision tree restarts failed
   actors. Since Week 2 all agents work on it in every path of a session
   (`runtime.spawn_session()`), and `python -m prototype` runs the TUT happy path with a
   stubbed LLM. The CLI session (`agentic-tutor run`) still runs in-process through LangGraph.
7. **Persistence of the session itself.** The Nadzorca actor saves its state, the message it is
   handling and the messages to send before each of these steps, and a restarted actor goes on
   from there (§9.1). A message that crashes it twice ends the session neutrally. Going on in a
   new process is not supported: the other agents would have lost their work, so
   `spawn_session()` discards an old snapshot. `open_session_store()` keeps the snapshots in
   `TUTOR_DATA_DIR/_sessions.sqlite`; no entry point runs sessions on actors with it yet (the
   prototype keeps them in memory). The LangGraph session uses an in-memory checkpointer.
8. **ProśbaOMateriały opens its own conversation** (fixed 2026-12-28, was decision D1). The
   Researcher asks the student for the goal and materials with `new_conversation_id(session_id,
   "materialy")` instead of reusing the order's `conversation-id`. One conversation-id now
   covers one protocol (fipa-query) and two agents (Researcher, AgentStudenta), as 11.2
   describes. Previously the order's conversation-id was reused, making one id cover two
   protocols and three agents — the one deviation of the prototype's log from Report B.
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
11. **A lasting technical failure ends the session neutrally, with the reason.** The report does not
   describe it. A model call of the Diagnostyk or the Tutor is repeated twice; then the
   Diagnostyk answers ZlecenieDiagnozy with `failure`, and the Tutor sends
   ZgłoszenieOpanowaniaZakresu as `failure`. The latter deviates from the report, which allows
   this protocol only without open gaps, but it is the only message from the Tutor to the
   Nadzorca. Porażka stays reserved for the initial supplement (D1). In MUT only the
   question fails (`failure` in Odpowiedź). A point supplement in which nothing could be
   verified (`error` and no verdicts) counts as such a failure too, not as a gap without
   materials. So does a failed web search, unless a material got a verdict anyway. The initial
   supplement makes the same distinction: it still ends with porażka (D1), but
   ZamknięcieSesji names the error and no KomunikatLuki is sent. The LangGraph session makes neither.
   To confirm with the team.
12. **SymPy can only take an acceptance back.** The model copies up to five calculations of an
   external material; one that is certainly false changes *zaakceptowany* into *wymaga
   uzupełnienia*. Everything ambiguous is left to the model: identities without a calculation
   (`(a+b)**2 = a**2+b**2`), notation (`e`, `i`, base of `log`, degrees), branches of roots and
   rounding. In a text about modular, binary or Boolean arithmetic only derivatives, limits, residues
   and integrals are checked. An integral or a sum must also be refuted numerically, because some symbolic
   results of SymPy are wrong. The text is never evaluated as Python code.
13. **No answer in the interview means a gap.** When the student answered none of the questions
   (or none were asked) and the model finds no gaps, the goal itself becomes the gap;
   otherwise the session would end with sukces without a single step.
14. **A question may overtake ZlecenieTrybuPytań**, as the student knows the mode first (10.4.2).
   The Tutor keeps it until the order arrives.
15. **A session that keeps crashing stops alone.** Each session, and each Reviewer, is an
   independent node of the supervision tree: after too many restarts only that node is stopped.
   A session is then reported to whoever started it; the next session of the subject starts a
   new Reviewer.
16. **A subject remembers all its goals.** Rule 2 gives every new session a new goal, and the report does
   not say which goal a continued session has. The web page offers the earlier goals whose materials
   were ready at least once (table `goals`, subject metadata outside BWB) and passes the chosen one to
   `spawn_session()`; it is achieved after sukces, unless every topic was given up. The CLI still
   continues the last goal only and does not write to `goals`.
17. **The student sees which materials a subject has.** The report gives reading of BWB only to the
   Reviewer, the Diagnostyk and the Tutor (p. 32). The list is read by the server, not by
   AgentStudenta: names, links, dates and whether they were withdrawn, never the content. The same
   holds for the progress of verification, which is read from the messages to the Reviewer.
18. **A lost connection is ZakończenieSesji.** Nobody would answer the agents any more, so the session
   ends neutrally and the page cannot return to it.
19. **A control question may be a task to calculate.** The report says that it checks the understanding
   of a step, and allows the Tutor a calculation tool for control answers (10.2). The Tutor keeps an
   expected answer (never sent), SymPy checks it where it can, and a gap is not *opanowana* after a
   wrong answer. **A departure from the report:** it builds a step only from the found fragments; here
   the rules and methods do come only from them, but the data of an example or a task may be the
   model's own. What the interview showed reaches the Tutor inside the list of gaps (`Gap.evidence`),
   because the Tutor may not read the answers (10.2).

## TODO

Done in Week 1: web search (`tools/web_search.py`, static catalog as the offline fallback),
PPTX / HTML parsing (`tools/parsers.py`). Done in Week 2: the web UI on the actors (`api/`, `web/`).

Still open:

* Diagnostyk: use archival exam tasks from BWB as a diagnostic task bank.
* Move the CLI session from LangGraph onto the actors.
* MENTOR: memory of the conversation (each question is answered on its own).
* Move storage from SQLite to the PostgreSQL schema in `kb/` (repository exists, agents do not use it).
