# Never name helper scripts after Python modules

- **Date:** 2026-12-21
- **What happened:** a check script called `struct.py` broke the pydantic import with an error about `ZoneInfo`.
- **Cause:** Python looks in the script's directory first, so `import struct` found my file.
- **Next time:** use descriptive names, e.g. `check_structured.py`. On a strange import error, first
  look at the names of the files next to the script.
