# Do not `cd` into a subdirectory in Bash

- **Date:** 2026-12-21
- **What happened:** after `cd src/agentic_tutor` the next command could not find `tests/` or `docs/`.
- **Cause:** the working directory carries over to later commands, also those sent in parallel.
- **Next time:** use paths from the repository root or a subshell: `(cd web && npm run build)`.
