# Researcher agent (Week 2, MG)

- **Date:** 2026-12-21
- **Branch:** `feat/researcher` (from `week2`)
- **Status:** done

## Summary
The supplement cycle (candidate list, PrzekazanieMateriałów / Werdykt loop, attempt counter, WynikUzupełnienia)
already works in `ResearcherAgent.run_cycle`. This task turns the Researcher into a complete actor and fixes the
bugs found during research.

Bugs in the current code (1-4 reproduced with a fake model, 5 read from the code):
1. A second *new* session of a subject with the same goal ends with porażka: known sources are skipped, so nothing
   is accepted in the cycle.
2. A rejected course file is verified again in the next session, because its id is random (`new_id("kurs")`).
3. An exception from the model aborts the cycle instead of ending in WynikUzupełnienia.
4. The search takes 8 hits before known ones are filtered out, so further good materials are never seen.
5. A different course file with a known name (`wyklad1.pdf#1`) is skipped as already known.

Gaps of the prototype's `ResearcherActor`: no `ŻądanieUzupełnienia` handler (dead letter), ZamknięcieSesji waits
until the running order ends, `ask` gives up after 30 s (student and Reviewer), `refuse` / `failure` of the Reviewer
are never matched, blocking search and model calls on the event loop, a second copy of the cycle loop.

## Scope
- In:
  - one cycle state shared by the in-process session and the actor;
  - bugs 1-5 with tests, `MAX_ATTEMPTS` limited to 3;
  - a complete `ResearcherActor` in `agents/`, also used by the prototype;
  - tests of the Researcher's protocols, update of `docs/design.md`.
- Out: other agents, moving the session to actors, PostgreSQL, model-based relevance ranking of candidates (10.2),
  a separate conversation-id for ProśbaOMateriały (open team decision), not re-verifying "wymaga uzupełnienia"
  materials in later requests.

## Plan
- [x] **Stage 1: shared cycle state and error handling (bug 3).**
  - `agents/researcher.py`: a `SupplementCycle` class without I/O: candidates, licznikPrób, accepted fragments,
    verdicts, technical failures. It answers "Kontynuować?" (`next_material()`), takes a verdict (`on_verdict()`,
    which says whether PoprawaMateriału is needed), a revised material or a failed verification / revision, and
    builds the `SupplementResult`. `run_cycle()` becomes a thin loop over it; `after_verdict()` stays until stage 4,
    because the prototype uses it.
  - A technical failure drops the material without raising licznikPrób (D3: an attempt is a verification that ended
    with a verdict). After 3 failures in a row the cycle ends; every verdict resets this count, so scattered
    rate-limit errors do not drop the rest of the student's materials. The error is logged, and `SupplementResult`
    gets an `error` field with its type (no message text, it may contain connection details).
  - The "no Reviewer object" error of `run_cycle()` stays outside this handling: it is a wiring mistake.
  - "wymaga uzupełnienia" for a course material (forbidden by rule 7) is not revised, so it cannot loop forever.
  - `config.py`: `MAX_ATTEMPTS` must be in 1..3.
  - Check: `tests/test_researcher_cycle.py`: model error while verifying and while revising, limit of failures in a row
    and its reset, revisions limited by the counter, course material never revised; a test of the setting.
- [x] **Stage 2: candidate list and the result for a known subject (bugs 1, 2, 4, 5).**
  - `tools/documents.py`: course material id = hash of source and content, like `material_id()` for web pages.
  - `find_candidates()`: a course material is known only when a BWB fragment (also a withdrawn one) has the same
    source and content (read with `kb.fragments(only_accepted=False)`, which the PostgreSQL twin also has); external
    materials are still compared by source; duplicates are dropped.
  - Search once more with a limit of 20 only when the first answer was full (8 hits) and fewer than `max_attempts`
    external candidates are left. A short or empty answer (also an outage) is not repeated.
  - Split `find_candidates()` into the search call and the filtering that reads the knowledge base, so that stage 3
    can run only the search in a thread.
  - An initial order also succeeds when nothing was accepted but BWB already covers the goal
    (`kb.coverage` with `coverage_min_score`, passed in by `runtime.py`). `new_fragment_ids` stays empty then.
    Point requests keep the report's rule, because the requester has just checked the coverage. Correct the docstrings
    that repeat the old rule (`ontology.py`, `agents/researcher.py`).
  - Check: one test per bug; "7 known + 1 bad hit" searches again, a short answer does not; a whole second new
    session in `tests/test_session_flow.py`; an uncovered goal
    still ends with porażka.
- [x] **Stage 3: `ResearcherActor`.**
  - New `agents/researcher_actor.py`; constructor takes the agent and the names of the student and the Reviewer.
  - ZlecenieUzupełnieniaBazy and ŻądanieUzupełnienia: `agree`, the cycle, then WynikUzupełnienia (`inform` /
    `failure`) to the sender in the same conversation. Content that cannot be read, or a request after
    ZamknięcieSesji: `refuse`.
  - The cycle runs in a task of the actor, not in the handler, so the actor keeps receiving. ZamknięcieSesji and
    `shutdown()` cancel it and no WynikUzupełnienia follows. Cycles run one after another (a lock).
  - `ActorStoppedError` counts as a cancellation, not as an error: a stop fails pending asks before `shutdown()` runs,
    and the requester would get a false porażka.
  - The student is awaited without a time limit, and every final act ends the wait: `refuse` / `failure` gives
    WynikUzupełnienia `failure`. The Werdykt is awaited up to `verdict_timeout` (default 600 s, since one
    model call may take 120 s with a retry and a fallback, and the Reviewer is shared). `refuse` / `failure` of the
    Reviewer is a technical failure; a timeout or an unknown Reviewer ends the cycle.
  - Only the search call and the revision run in `asyncio.to_thread`. Knowledge base reads stay on the event loop,
    because sessions share one SQLite connection and its reads are not locked.
  - Late replies (Werdykt, PrzekazanieCeluiMateriałów) are logged and ignored, the Reviewer's `agree` is a no-op.
  - Any other error ends in WynikUzupełnienia `failure`, so the requester never waits for nothing.
  - Check: new `tests/test_researcher_actor.py` on `ActorSystem` with a scripted Reviewer and student: both orders,
    revision, refuse / failure of the Reviewer and of the student, timeout, late Werdykt, stop with a message waiting in
    the mailbox, close while waiting for the student and for the Werdykt, two requests in a
    row, no leaked tasks.
- [x] **Stage 4: prototype and documentation.**
  - `prototype.py`: use the new actor, delete its own `ResearcherActor`; delete `after_verdict()`.
  - `docs/design.md`: traceability, safety table, decision 5, new decisions (success for a covered goal, technical
    failures); `docs/plan.md`: tick the Researcher item; `docs/prototype-verification.md`: the class has moved.
  - Check: `tests/test_prototype.py` unchanged and green, `python -m prototype` ends with success and the same
    31 messages.

## Decisions
- **An initial order succeeds when BWB already covers the goal.** Approved by the user. It departs from "sukces ⇔ at
  least one material accepted in this cycle", but otherwise a filled BWB makes every later new session fail, against
  D4 and 9.1. To confirm with the team. Rejected: verifying known materials again (duplicates in BWB).
- **A stable course id means a file rejected for one goal is skipped for other goals of the subject too.** This is
  what the report says (the registry is per subject), although "brak związku z celem nauki" depends on the goal.
- **The coverage test for that success is the existing keyword score, although it is loose.** It counts "całka
  Lebesgue'a" as covered by a base about residues. Checked on ten goals: a stricter score would reject a correct goal
  written as a full sentence, so keywords cannot separate the two. A false success is mild, because the Diagnostyk then
  checks every gap (with the same loose score, but on narrower topics); a false porażka ends the session. Rejected: a model call to
  judge coverage (more requests, not in the scope).

## Log
- 2026-12-21, plan review: changes needed, 9 remarks. Accepted: handling of the student's `refuse`, knowledge base reads
  only on the event loop, `ActorStoppedError`, condition of the second search, failures counted in a row with the
  reason in the result, late replies, files and documents missing from the plan. Rejected: narrowing the success for a
  covered goal. "A known fragment must be among the covering ones" filtered out none of the ten goals tried, and "no
  external candidate rejected in this cycle" would bring bug 1 back, because a web search usually returns a new
  irrelevant page.
- 2026-12-21, stage 1: done. Review: the warning hid the cause of a failure; it now names the place of the error, still
  without its message. The review also found an older bug: a malformed URL in the search results (`httpx.InvalidURL`)
  aborts the cycle. Moved to stage 2.
- 2026-12-21, stage 2: done, with the `httpx.InvalidURL` fix from stage 1. Review: the new hash crashed on half of a
  surrogate pair from a broken PDF, and two conditions had no test. All fixed.
- 2026-12-21, stage 3: done. Review: no functional bug, but the actor's own copies of the stage 2 rules, `shutdown()` and
  the threaded revision had no test; added, and checked by breaking the code on purpose. Also: an order interrupted by a
  stop is dead-lettered, late replies to ProśbaOMateriały are ignored, a `refuse` / `failure` is named in the log, and
  a ŻądanieUzupełnienia can no longer claim to be an initial order.
- 2026-12-21, stage 4: done. The prototype's log is identical before and after (31 messages, ids masked). Review: OK, one
  wrong entry in the safety table, fixed.
- 2026-12-21, final review: changes needed. The stage 2 fix for broken PDF characters covered only the id, so such chunks
  still failed later and three of them ended the cycle; the text is now cleaned in the parser. `SupplementCycle` also
  checks the limit of 3 itself. No remark rejected.
- 2026-12-21, after the task: merged into the local `week2` (fast-forward). All 35 `pg` tests passed on PostgreSQL 19 in a
  temporary container.

## Left open
- Neither `week2` nor `feat/researcher` is pushed; both wait for the user's permission.
- The wider search downloads the first 8 pages again. Acceptable for now; a cache of page texts would remove it.
- Cancelling a cycle does not stop a search or model call already running in its thread, so the process may wait for it
  on exit (up to the model timeout). Matters when the CLI moves onto the actor runtime.
- Not run: a real model, real web search, the Researcher on the PostgreSQL knowledge base.
- For the Reviewer actor (AM): it must answer `failure` when the model fails (today it is restarted and stays silent, so
  the Researcher waits until `verdict_timeout`), and it must not block the event loop. If it writes to the knowledge
  base from a thread, `KnowledgeBase` needs a lock on reads too.
