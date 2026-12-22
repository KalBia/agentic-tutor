# Lessons

- [Never name helper scripts after Python modules](script-names.md) - `struct.py` shadowed the stdlib
- [Do not `cd` into a subdirectory in Bash](cd-in-bash.md) - the directory carries over to later commands
- [The model sometimes garbles symbols in formulas](garbled-gemini-symbols.md) - Unicode junk instead of "2π" from Gemini
- [Do not parse shell commands, hook in where the decision is made](parsing-shell-commands.md) - the first `main` guard had a dozen gaps
- [A script using `git` or `rm` must stop when its setup fails](temp-dir-scripts.md) - the hook test could have changed the real repo
- [Break the code on purpose to check new tests](break-code-to-check-tests.md) - half of the deliberate breakages went unnoticed
- [Test what happens between the agents](between-agents.md) - three bugs left after seven reviewed stages
- [Mockups with as much data as a real user has](mockups-with-real-data.md) - a reviewed design failed on search and scale
- [Go through one session on the real model before the last review](scripted-model-hides-format.md) - formulas came as plain text
