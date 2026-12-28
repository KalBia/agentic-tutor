# Fixes after the review of PR #12

- **Date:** 2026-12-28
- **Branch:** `week2`
- **Status:** done

## Summary
A code review of the whole pull request found eight bugs and a test that failed at random. The user asked to fix all of them.

## Scope
- In: the eight findings, the test, a regression test for each fix, `docs/design.md`.
- Out: anything else noticed on the way (see "Left open").

## Plan
One commit per finding, the whole suite before each.
- [x] The test that failed at random (`tests/test_api_ws.py`).
- [x] A failed web search is a technical error; queries are cut to the limits of the provider.
- [x] A course file unrelated to one goal is tried again for another.
- [x] Every subject has its own Reviewer.
- [x] The Reviewer answers with `failure` when the knowledge base cannot be read.
- [x] Modular, binary and Boolean arithmetic is not refuted.
- [x] Calculations are checked also under a lower memory limit of the system.
- [x] A web address that cannot be decoded keeps its link.
- [x] Final review.

## Decisions
- **The key of the registry contains the goal** for a course file rejected as unrelated, so neither the schema of SQLite nor
  that of PostgreSQL changes. Rejections stored before this change still apply to every goal.
- **Limits of queries per provider.** Tavily documents "under 1500" characters (900 worked, see the entry about the stricter
  Reviewer), Brave 400 characters and 50 words. The end is cut off, so a very long query loses the name of the subject.
- **A word such as "modulo" anywhere in the text switches off the check of plain arithmetic,** because it often stands far from
  the calculation. A missed error costs less than a correct material changed into a wrong one.

## Log
- 2026-12-28: all fixes done, each with a test.
- 2026-12-28, final review: one important remark, two minor. Accepted: the filter of modular arithmetic matched `z_0` and `z₂`,
  so it switched off the check in texts on complex analysis; a file both unreadable and unrelated is skipped for every goal.
  Rejected: `f \equiv 0` and "przystające" also match, but there a missed error costs less than a wrong correction.

## Left open
- When the search failed but a course file was rejected, the student still hears about a lack of materials (decision 11 counts
  any verdict).
- `pg` tests were skipped (no database); `kb/` was not changed.
