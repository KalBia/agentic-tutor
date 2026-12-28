# Flaky test of stopping the system

- **Date:** 2026-12-28
- **Branch:** `fix/flaky-stop-test`
- **Status:** done

## Summary
`test_stopping_the_system_releases_whoever_waits_for_a_session` failed on `main` after PR #12 was merged, and in 6 of 60 runs
also before the last fixes in it. A trivial change of one test, so there was no plan and no review.

## Decisions
- **The test was wrong, not the code.** The student kept giving an unreadable mode. When the system stopped during such an
  answer, the Nadzorca could not ask again and closed the session as neutral, which `ActorSession.wait()` rightly returns.
  The student now does not answer, so there is nothing to close the session.
