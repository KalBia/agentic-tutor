# Go through one session on the real model before the last review

- **Date:** 2026-12-22
- **What happened:** The page was clicked through many times with a scripted model whose answers had tidy LaTeX in
  dollars. The first session with Gemini showed formulas as plain text (`z_0`, `a_{-1}`) and three sources with the same
  name, `example.org`.
- **Cause:** The scripted answers were written by the author of the page, so they had exactly the format the page expected.
- **Next time:** As soon as a screen shows text of the model, do one short session on the real model (the limits are in
  `CLAUDE.md`), then copy its real answers into the scripted model and into the tests.
