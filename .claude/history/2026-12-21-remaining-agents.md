# Remaining agents: Nadzorca, Reviewer, Diagnostyk, Tutor (Week 2)

- **Date:** 2026-12-21
- **Branch:** `feat/agents` (from `week2`)
- **Status:** done

## Summary
The logic of the four agents mostly exists and works in the LangGraph session, but only the Researcher is a complete
actor. The actors of the other four live in `prototype.py` and cover the TUT happy path only. This task turns them
into complete actors in `agents/`, as was done for the Researcher.

Bugs of the prototype's actors (1-6 reproduced with fakes, 7-9 read from the code):
1. Nadzorca: MUT or an unknown mode crashes the actor; the restart loses the session state and the session never closes.
2. Nadzorca: ZakończenieSesji has no handler (dead letter).
3. Tutor: the step limit is checked only for "powtórzenie", so repeated "pogłębienie" never ends.
4. Reviewer: a model error restarts the actor without an answer, so the Researcher waits until `verdict_timeout`.
5. Reviewer: ZgłoszenieNiespójności has no handler.
6. Diagnostyk: reads the goal stored per subject, which another session of the subject may have overwritten.
7. Diagnostyk and Tutor never send ŻądanieUzupełnienia; the Tutor has no MENTOR role.
8. Questions to the student time out after 30 s and crash the asking actor.
9. Model calls run on the event loop and block every actor.

Found during the plan review:
10. LangGraph session: the feedback after a control answer has sender and receiver swapped (student -> Tutor).
11. Supervision tree: a session whose actor keeps failing uses up the restarts of the root, which stops the whole system,
    also the other sessions (reproduced).

## Scope
- In:
  - a base class of session actors taken out of `ResearcherActor`;
  - complete actors: Reviewer (also PRZEGLĄD and calculation checks with SymPy), Nadzorca (with durable session
    state), Diagnostyk, Tutor (NAUCZYCIEL and MENTOR);
  - rules shared by the actors and the LangGraph session, without a second copy;
  - a function that starts a session on the actor runtime; the prototype on the new classes; tests of whole sessions;
  - documentation.
- Out: web UI, moving the CLI and the WebSocket onto actors, agents on PostgreSQL, resuming a session after a restart
  of the whole process, conversation memory of the MENTOR.

## Plan
In stages 2 and 4-6 the prototype switches to the new class and its own copy is deleted in the same commit, so the
happy path checks every stage. Every stage: new tests checked by breaking the code on purpose, then the full suite and Ruff.

- [x] **Stage 1: base class and the goal of a session (bugs 6, 8, 9).**
  - New `agents/session_actor.py`: `SessionActor(Actor)` with what `ResearcherActor` has today: work in a task of its
    own, cancelled by ZamknięcieSesji and `shutdown()`; `closing`; waiting for the final act (`_final_answer`); refusing;
    ignoring late replies. An order or request whose `reply_with` was already handled is ignored (a restarted Nadzorca may
    repeat one). `ResearcherActor` is built on it and keeps its own rule for failures.
  - A helper `call_model()` in the same module runs a model call in a thread, tries up to 3 times with pauses of 10 s and
    30 s (a parameter, 0 in tests; the limit is about 15 requests a minute) and then raises `ModelFailedError`. Used by the
    Diagnostyk and the Tutor. The Reviewer does not retry: the Researcher counts its failures, and three tries (each up to
    4 HTTP requests and 480 s) would exceed `verdict_timeout`.
  - Cel nauki: one `LearningGoal` object per session (the class existed, unused) (environment resource, 10.2), passed to the Researcher (stores
    what the student sent) and the Diagnostyk (reads). It is created outside the actors, so it survives their restart; a
    continued session starts with the goal remembered for the subject. The Nadzorca and the Tutor do not get it, as
    their permissions say. `SupplementRequest.goal` becomes optional and the Researcher fills it in for a point request.
  - Check: `tests/test_researcher_actor.py` stays green without changes to its assertions; tests of `call_model` (success after
    an error, three errors, cancellation), of a repeated order and of two sessions of one subject with different goals.
- [x] **Stage 2: Reviewer (bugs 4, 5, 9).**
  - `agents/reviewer.py`: split verification and re-verification into a model part (may run in a thread) and a knowledge
    base part (event loop only, because the shared connection has no lock on reads). `handle_material()` and
    `handle_inconsistency()` stay as the composition used by the LangGraph session and the CLI.
  - New `agents/reviewer_actor.py`. One instance per subject, so it is not a session actor and does not receive
    ZamknięcieSesji. It handles one message at a time in the handler itself: the mailbox is the queue of D4.
    PrzekazanieMateriałów: `agree`, then Werdykt. ZgłoszenieNiespójności: `agree`, then WynikPonownejWeryfikacji.
    `refuse`: unreadable content, a fragment that is missing, already withdrawn or of another subject. `failure`: the
    verification could not be done.
  - An accepted material whose source and content are already an accepted fragment is not written again; the Werdykt names
    the existing fragment. Two sessions may queue the same page before either is verified. The model is still asked, because
    the topic or goal may differ.
  - Check: `tests/test_reviewer_actor.py`: the verdicts and what lands in BWB and in the register, course rules, all refuse
    and failure cases, the actor works on after a failure, no interleaving of two requests, other actors not blocked.
- [x] **Stage 3: calculation checks with SymPy.**
  - `sympy` in the main dependencies (and only it in `uv.lock`).
  - New `tools/calculations.py`: an own parser over `ast` with a list of allowed nodes, names and functions (arithmetic,
    elementary functions, `diff`, `limit`, `residue`, definite `integrate` and `summation`); never `sympify`/`parse_expr`,
    which use `eval`. Limits on the number and length of equalities. The work runs in a child process (`python -m`, JSON on
    stdin) with a time limit, on POSIX also with a memory limit.
  - Result per equality: confirmed (the difference simplifies to 0), refuted, undecided. Only two kinds can be refuted:
    without free symbols, when a high-precision comparison shows a clear difference; with the same free symbols on both
    sides and a calculation in it (`diff`, `limit`, `residue`, `integrate`, `summation`), when the values differ at every
    sample point (positive integers, other reals, complex numbers) and at least 3 points could be computed.
  - Everything else is undecided: other equalities with free symbols (`x**2 = x + 1` is an equation to solve and
    `conjugate(z) = 1/z` holds on a circle, so a difference proves nothing), different free symbols on the two sides (a
    definition), a decimal fraction (rounding), an indefinite integral (constant), a time-out, a parse error.
  - `ReviewAssessment` gets `equalities` (empty by default) and the prompt says what to put there. Only for an external
    material the model accepted: a refuted equality changes the verdict to "wymaga uzupełnienia" and is named in the
    justification. A failing checker never blocks a verdict (logged).
  - Check: `tests/test_calculations.py`: true, false and undecidable equalities (a false residue; a false
    derivative; `x**2 = x + 1`; `conjugate(z) = 1/z`; `sqrt(x**2) = x`; `sin(n*pi) = 0`), attempts to run code, an expression that would take forever; tests of the verdict with a fake checker.
    One test starts the real child process, the rest call the functions directly.
- [x] **Stage 4: Nadzorca (bugs 1, 2, 8).**
  - New `storage/sessions.py`: `SessionStore`, SQLite file `_sessions.sqlite` in `data_dir` (no subject can get this
    name), used by the Nadzorca only. It also keeps the last snapshot in memory and serves an actor restart from there, so a
    failed write (logged, the session goes on) cannot bring back an older, open state.
  - New `agents/supervisor_actor.py`: a deterministic automaton that never waits inside a handler (`tell` and handlers, no
    `ask`), so ZakończenieSesji works in every phase. Its snapshot (session state, StartSesji, the outstanding order or
    query, the message being handled, messages still to be sent) is saved before the messages are sent. `startup()` loads it: a restarted Nadzorca
    goes on, and a session with a termination is never closed again, only its unsent messages go out.
  - Paths: new / continued; TUT; MUT; failed initial supplement (KomunikatLuki, porażka); ZakończenieSesji at any time
    (neutralne); unknown mode (asks again); `refuse` / `failure` of an order or an order that cannot be delivered
    (initial supplement: porażka, otherwise neutralne with the reason); a WybórTrybu refused or impossible to deliver
    (neutralne). A second StartSesji is refused. Messages that do
    not answer the outstanding order, or come after the end, are logged and ignored.
  - ZlecenieDiagnozy puts the Tutor on the list of agents to notify at once. Today it gets there with the Diagnostyk's
    final inform, so a student leaving just before it would leave the Tutor running.
  - The message being handled is a part of the snapshot too, because the runtime does not deliver it again after a crash.
    `startup()` handles it once more; a second crash on it closes the session neutrally with the reason. One write removes
    it and stores its effects, so it is never applied twice. Unsent messages are cleared by a second write after sending; a
    restart in between repeats them with the same `reply_with`.
  - `agents/supervisor.py`: a neutral end gets a reason and its own text for a technical failure. Today the text always says
    that the student asked for it.
  - Check: `tests/test_supervisor_actor.py`: every path above, ZakończenieSesji in each phase and crossing with
    ZgłoszenieOpanowaniaZakresu, a crash *on* each kind of message (once and twice), between saving the termination and
    sending, and after a failed write.
- [x] **Stage 5: Diagnostyk (bugs 6-9).**
  - `agents/diagnostician.py`: separate knowledge base reads from model calls. No answered question and an empty gap list from
    the model give one gap, the goal itself (otherwise the session would "succeed" without teaching anything).
  - New `agents/diagnostician_actor.py`: ZlecenieDiagnozy: `agree`, interview without a time limit (a `refuse` counts as no
    answer), gap list, coverage of every gap, ŻądanieUzupełnienia for uncovered ones, PrzekazanieListyLuk, final `inform`.
    Three model errors in a row: `failure`, no list is handed over.
  - WynikUzupełnienia is awaited without a time limit: the Researcher always answers, and a limit would turn a slow cycle
    into a false niepokryta. A `refuse` or an undeliverable request is a technical failure, not niepokryta. Same for the Tutor.
  - The coverage rule (covered by BWB or by the new fragments, otherwise niepokryta) is shared with `diagnostician_gaps`.
  - Check: `tests/test_diagnostician_actor.py`: zero questions, covered / supplemented / failed gaps, the goal of the right
    session, model failure, closing while waiting for the student and for the Researcher.
- [x] **Stage 6: Tutor (bugs 3, 7-9).**
  - `agents/tutor.py`: `TeachingPlan`, the KROK* rules without I/O: next open gap, uncovered gaps to announce, the effect of
    a decision, the step limit after *any* decision, ZgłoszenieOpanowaniaZakresu only without open gaps. Used by the graph
    nodes and the actor.
  - New `agents/tutor_actor.py`. NAUCZYCIEL: step, control question without a time limit (a `refuse` counts as no answer),
    decision, ŻądanieUzupełnienia for a gap without coverage, KomunikatLuki. Three model errors in a row:
    ZgłoszenieOpanowaniaZakresu with `failure`, and the Nadzorca closes the session neutrally (see Decisions).
    MENTOR: questions one after another; Odpowiedź with sources, or ŻądanieUzupełnienia and then Odpowiedź or KomunikatLuki
    (`failure`); a model failure answers that question with Odpowiedź / `failure` (KomunikatLuki would claim a failed
    supplement) and the mode goes on. A question that arrives before
    ZlecenieTrybuPytań is held; in TUT mode it is refused.
  - Sources are checked again right before sending: a fragment withdrawn during the model call means a new step or answer.
  - The feedback after a control answer is sent as in `docs/design.md`, decision 2: `inform`, Tutor -> student, in the
    conversation of the control question, without `in_reply_to`. Bug 10 is fixed in the graph. In the prototype the student
    must tell this `inform` from a question, and both tables of the choreography get a row (31 -> 32 messages).
  - Check: `tests/test_tutor_actor.py`: every branch above, the limit with "pogłębienie" only, grounding with a fragment
    withdrawn in the meantime, closing in each wait; `tests/test_session_flow.py` stays green.
- [x] **Stage 7: whole sessions and documentation.**
  - `runtime.py`: `spawn_session()` starts one supervision node per session and, outside of it, one Reviewer per subject.
    A continued session gets the goal remembered for the subject (with a test). It discards an old snapshot with the same
    session id (resuming in a new process is out of scope). After ZamknięcieSesji the node is stopped and its actors
    unregistered. The prototype uses it, with a session store in memory.
  - Bug 11, `orchestrator/supervision.py`: a session node that gives up is stopped and reported to whoever started the session.
    It is not restarted (its agents would have lost their work) and does not escalate to the root.
  - `tests/test_actor_sessions.py`: TUT with a gap to supplement, MUT, failed initial supplement, a student leaving, two
    parallel sessions of one subject with one Reviewer, a Nadzorca restarted in the middle, one session
    giving up while the other goes on. No leaked tasks.
  - By hand with the configured remote model: one TUT and one short MUT session on actors, at most 50 requests, started with
    a single small one. Read the texts, not only the result.
  - `docs/design.md` (with the new decisions), `docs/plan.md` (four items), `docs/prototype-verification.md`, `README.md`.

## Decisions
Approved by the user:
- **A lasting model failure in the diagnosis or in teaching ends the session neutrally, with the reason.** The report does
  not describe it. Porażka is reserved for the initial supplement (D1) and sukces would be untrue. In MUT only the question
  fails.
- **SymPy sandbox: an own parser and a child process with limits.** Rejected: Docker, which isolates better but would be
  needed on every machine and in CI.
- **A refuted equality only blocks an acceptance; SymPy never accepts a material.** Course materials are not checked
  (rule 7).

Made in the plan, after its review:
- **The Tutor reports a lasting model failure with ZgłoszenieOpanowaniaZakresu / `failure`.** The report allows this protocol
  only without open gaps, but it is the only message from the Tutor to the Nadzorca. A deviation, to be recorded in
  `docs/design.md` and confirmed with the team. Rejected: a new protocol.
- **SymPy refutes less than possible.** A false `(a + b)**2 = a**2 + b**2` stays undecided. The alternative would send correct
  materials back, which costs an attempt and asks the Researcher to "fix" a correct text.

## Log
- 2026-12-21, research: 276 tests pass, 35 `pg` tests skipped (no database).
- 2026-12-21, plan review: changes needed, 12 remarks and one older bug, all accepted. The most important: a restarted Nadzorca
  would lose the message it was handling and hang; SymPy would have refuted equations and conditional identities; one failing
  session stops the whole system.
- 2026-12-21, stage 1: done. Review: OK, three minor remarks, all accepted: the goal of a point request is filled in when its
  turn comes, orders without `reply_with` are not taken for repeats, the goal of a continued session is written into stage 7.
- 2026-12-21, stage 2: done. Review: changes needed, all accepted: a page withdrawn while it waited on the list of another
  session came back as a new fragment (now refused), and half of the deliberate breakages went unnoticed by the tests.
- 2026-12-21, stage 3: done. Changes to the plan: a confirmed and an undecided equality have the same effect, so only "refuted"
  is worked out. Branches of roots and logarithms are undecided too. Tried with the real model (4 requests): at first it wrote the
  correct result instead of the wrong one of the material, so it now quotes the material before the equality and before the
  verdict; after that the false limit was refuted and the correct and the tricky material were accepted.
  Review: changes needed, all accepted. Correct equalities were refuted, because some integrals of SymPy are wrong and because
  notation was read too literally (`e`, `i`, `log`, degrees, real cube roots, `y` as a function of `x`). An integral or a sum
  is now refuted only when a numerical method agrees, ambiguous notation is undecided and so is a difference below 1% between
  numbers. Checked on 304 correct (none refuted) and 26 false equalities (all refuted).
- 2026-12-21, stage 4: done. Review: changes needed, all accepted: `on_closed` was called again by every late message and an error
  in it could stop the whole system; a locked session file held up all the agents for 5 s.
- 2026-12-21, stage 5: done. Review: changes needed (small), all accepted: no test protected waiting without a time limit, and a gap
  list that does not reach the Tutor is now a `failure`, otherwise the Nadzorca would wait for ever.
- 2026-12-21, stage 6: done. Review: OK, three minor remarks. Accepted: a question held until the mode is known is refused when
  the session closes; a test of mastery in the last allowed step. Rejected: a separate text for a gap whose supplement failed
  only in the Tutor. The Diagnostyk's uncovered gaps have a failed supplement behind them too, so for the student both are "no
  verified materials", in the LangGraph session as well. Also fixed an older unstable test (`test_orchestrator_actor.py`).
- 2026-12-21, stage 7, by hand with Gemini on actors: a first try ended with connection errors (6 calls); both sessions still
  closed properly. The second one worked (23 requests). TUT: 4 of 6 materials accepted (the wrong one and the one off topic
  rejected), 2 questions, 2 gaps, 6 steps, one gap mastered and one announced after the step limit, sukces. MUT: an answer
  with sources and a KomunikatLuki for a question off topic, neutralne. The texts made sense, except "2π" garbled three times
  (known, see the lesson). 36 requests in the whole task, the failed ones included.
- 2026-12-21, stage 7: done. Review: OK, three minor remarks, accepted: two sentences of the design document, a test of `retire()`
  called twice, and the limits of a Reviewer that gave up, written down below.
- 2026-12-21, final review: changes needed, six remarks, all accepted. A supplement in which nothing could be verified is a
  technical failure, not a gap; the Researcher waits after a failed verification and repeats a failed revision; the
  Diagnostyk and the Tutor check the coverage again after a failed supplement, because a parallel session may have obtained the
  material (R8); a second start of a running session no longer deletes its state. No second round: the fixes follow the
  remarks and each has a test that fails without it.
- 2026-12-21, closed. All tests pass on Python 3.12 and 3.14, except 35 `pg` tests skipped (no database, `kb/` not changed).
  By request of the user the commits went to `week2` by rebase; `feat/agents` was not pushed.

## Left open
- The LangGraph session has the older behaviour in two places: a technical failure of a supplement looks like a gap without
  materials, and the Tutor's ŻądanieUzupełnienia carries the goal, which the Tutor may not read.
- A message on which the Reviewer crashes is lost (older), so its sender waits for the verdict timeout (10 minutes). When the
  Reviewer gives up altogether (4 crashes in 10 s), only the next session of the subject starts a new one.
- A repeated step does not see the previous step or the student's answer, so the Tutor may repeat itself.
- MENTOR has no memory of the conversation (out of scope).
- To confirm with the team: decisions 2, 8, 9 and 11-15 in `docs/design.md`.
- Withdrawing a fragment and writing the reason to the register are two transactions (older): an error between them leaves a
  withdrawn fragment without a reason.
