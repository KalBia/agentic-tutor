# Design → code traceability

Source of truth: [`AASD_ZIN2.pdf`](AASD_ZIN2.pdf) — *Raport B: Projektowanie systemu
agentowego* (Gaia + BPMN + FIPA). This page maps every model of the report onto
the code base, and lists the implementation decisions the report leaves open.

## Agent model (§8) → `src/agentic_tutor/agents/`

| Agent type (report) | Roles | Instances | Module | LLM |
|---|---|---|---|---|
| AgentStudenta | STUDENT | 1 / session | `cli.py` (human interface) | — |
| Nadzorca | LOKAJ | 1 / session | `agents/supervisor.py` | none — deterministic automaton (§10.2) |
| Researcher | BADACZ | 1 / session | `agents/researcher.py` | material revision |
| Reviewer | RECENZENT | **1 / subject**, shared | `agents/reviewer.py` | verification (`REVIEWER_MODEL_NAME` may differ, §10.2) |
| Diagnostyk | DIAGNOSTYK | 0..1 / session | `agents/diagnostician.py` | questions, analysis, gap list |
| Tutor | NAUCZYCIEL + MENTOR | 0..1 / session | `agents/tutor.py` | learning steps, decisions, answers |

`runtime.build_session_agents()` wires one session; pass an existing
`ReviewerAgent` to share it between concurrent sessions of a subject (D4).

## Environment model (§3) → `ontology.py`, `storage/knowledge_base.py`, graph state

| Resource | Where |
|---|---|
| BWB, Rejestr werdyktów | SQLite per subject (`TUTOR_DATA_DIR/<subject>.sqlite`); write access only via `KnowledgeBaseWriter`, held by the Reviewer |
| Stan sesji | `SessionState` (supervisor.py) — safety of LOKAJ enforced in `set_mode()` / `close()` |
| Licznik prób | local variable of `ResearcherAgent.run_cycle()` (D3) |
| Lista luk, Krok nauki, Pytanie/Odpowiedź diagnostyczna | `SessionGraphState` (`graph/state.py`) |
| Cel nauki | graph state; also remembered per subject so a *continued* session can reuse it |
| Materiały niezweryfikowane | `Material`, never stored unless accepted |

## Interaction model (§5) and FIPA (§11) → `acl.py`

* `GaiaProtocol` enumerates the 19 exchanges; `Performative` / `InteractionProtocol`
  the FIPA-ACL acts and protocols; `ACLMessage` is the envelope of §11.2
  (`conversation-id`, `reply-with`, `in-reply-to`, `ontology = bwb-nauka-v1`, JSON content).
* Every message is appended to `state["transcript"]`; `agentic-tutor run --trace` prints it.
  Tests assert the ordering against the choreography (Fig. 11).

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
| 0 ≤ licznikPrób ≤ 3; counts only external non-accepted verdicts; rejected materials never resent; point request stops at first acceptance | `ResearcherAgent.run_cycle` |
| Grounding: step/answer sources ⊆ accepted BWB fragments, ≠ ∅ | `TutorAgent` sets `sources` from the fragments it was given; withdrawn fragments filtered out |
| Failed gap/question supplement does not end the session (D1) | `teacher_next`, `mentor` |

## Implementation decisions not covered by the report (to confirm with the team)

1. **Step limit per gap.** The report bounds supplement cycles but not the
   repeat/deepen loop of NAUCZYCIEL. To guarantee termination, after
   `MAX_STEPS_PER_GAP` steps without mastery the gap is marked *niepokryta* and
   the student gets KomunikatLuki. Alternative: keep it open until the student ends the session.
2. **Feedback after a control answer** is sent as an `inform` in the
   KontrolaZrozumienia conversation; the interaction model has no separate message for it.
3. **Inconsistency reports** (ZgłoszenieNiespójności) bypass the session graph:
   AgentStudenta talks directly to the per-subject Reviewer (`cli.report_inconsistency`),
   which matches the asynchronous, cross-session nature of PRZEGLĄD.
4. **Coverage** (`pokrycie(l, BWB)`) is a keyword-overlap score with threshold
   `coverage_min_score`. Replace with embeddings / a vector index.
5. **Already-known sources** are skipped by the Researcher, in addition to
   registry rejections, so accepted materials are not re-verified (§9.1).
6. **In-process agents.** Agents are Python objects exchanging `ACLMessage`s
   synchronously inside one LangGraph run; there is no message bus. Moving to a
   FIPA platform (e.g. SPADE) means turning each `handle_*` method into a behaviour.
7. **Persistence of the session itself** uses an in-memory checkpointer; the
   Supervisor-restart requirement (§9.1) needs a persistent saver (`langgraph-checkpoint-sqlite`).

## TODO (stubs in the bootstrap)

* `tools/search.py` — real web search instead of the static catalog.
* `tools/documents.py` — PPTX / HTML parsing.
* Reviewer: calculation tool (Python + SymPy) to check derivations (§10.2).
* Diagnostyk: use archival exam tasks from BWB as a diagnostic task bank.
* Web UI (`web/`, §10.2) as an alternative AgentStudenta.
