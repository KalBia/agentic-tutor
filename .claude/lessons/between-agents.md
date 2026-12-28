# Test what happens between the agents, not only each agent

- **Date:** 2026-12-21
- **What happened:** every agent had its tests and its own review, and still the final review found three bugs where
  agents meet: a technical error of the Reviewer reached the student as "no materials" and ended with sukces, three quick
  errors ended a new session, and a material accepted by a parallel session was reported as a gap.
- **Cause:** the partners in the tests of one agent were scripted, so they never did what the real ones do. An `error`
  field was filled in by one agent and read by none.
- **Next time:** for every message ask who reads each field of it. Write the tests of whole sessions
  (`tests/test_actor_sessions.py`) early, and include a failing model and two parallel sessions of one subject.
