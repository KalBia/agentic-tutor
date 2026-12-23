# Break the code on purpose to check that new tests detect it

- **Date:** 2026-12-21
- **What happened:** the tests of the Researcher actor passed at the first try, but two of my own six deliberate
  breakages and later eight of the reviewer's sixteen went unnoticed.
- **Cause:** the tests checked results that came out the same with and without the rule, or covered only the other copy
  of a rule that exists in two drivers.
- **Next time:** after writing tests, remove each important rule in a copy of `src` and `tests` (never in the working
  tree) and check that something fails. The copies can be tested in parallel.
