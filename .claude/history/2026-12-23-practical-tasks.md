# Worked examples and practical tasks from the Tutor

- **Date:** 2026-12-23
- **Branch:** `week2` (directly, at the user's request; pushed only with their consent)
- **Status:** done

## Summary
A student who wanted to learn adding fractions was asked only about theory, got nearly the same step four times and "achieved"
the goal without a single calculation, although the sources had worked examples. The Tutor now shows a worked example, gives a
task to calculate and remembers the earlier steps.

## Scope
- In: instructions and rules of the Tutor, what the Diagnostyk notes about a gap, checking results with SymPy.
- Out: step limit, choice of fragments, the page, question mode.

## Plan
- [x] Stage 1: example, task, expected answer, memory of the session; `agents/tutor.py`, `agents/diagnostician.py`,
  `ontology.py`; check: tests, deliberate breakages, tasks and verdicts of the real model, the same session about fractions.

## Decisions
- **The interview reaches the Tutor only as `Gap.evidence`.** Report B (10.2) gives the Tutor the list of gaps, not the answers
  of the interview, so the Diagnostyk writes down what the student could not do. Used only in the first step of a gap; later the
  model went back to the same numbers in every step.
- **Rules and methods come from the knowledge base, the data of a task may be the model's own.** Grounding is about the
  knowledge that is taught. Fragments rarely have a second task of the same kind.
- **The expected answer is not trusted blindly.** Without working the task out first, the model gave 1 and 3 as the eigenvalues
  of [[3, 1], [0, 2]]. Now it writes the solution before the result, SymPy checks what it can (a refuted step is written once
  more), and the judge works the task out again.
- **The code refuses mastery after a wrong answer** (`DecisionDraft.correct`), whatever decision the model gives.
- **The example is a list of lines joined by the code.** Inside one text the model often lost the line breaks.

## Log
- 2026-12-23, stage 1: done. Expected answers of the final version: 4 of 4 right. Verdicts: 7 of 7 right, also with a wrong
  expected answer. In the session about fractions every step had another example and another task, "3/10" and a general
  sentence instead of a result were refused. The goal was reached after a right sum in an earlier version; the last session was
  not finished. Gemini: 52 requests.
- 2026-12-23, final review: one important remark, three minor, all accepted. An example refuted twice was still taught; now
  only the method and the task remain. A failed correction no longer costs the whole step, a leading minus is kept in the
  example, and the departure from the report is written down. Checked with tests only.

## Left open
- The accuracy was measured on a few tasks; the model may still give a wrong result that SymPy cannot check (matrices).
