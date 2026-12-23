# Do not parse shell commands, hook in where the decision is made

- **Date:** 2026-12-21
- **What happened:** a hook that guessed from the command text whether it changes `main` passed my 38 cases, and
  the review still found a dozen gaps and false blocks.
- **Cause:** Bash offers many ways to write the same thing, and the cases covered only those I had thought of
  while writing the code.
- **Next time:** find the place that knows the fact directly (here: git hooks receive the branch name). When every
  fix uncovers another exception, change the approach.
