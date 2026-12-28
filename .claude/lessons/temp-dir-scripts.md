# A script using `git` or `rm` must stop when its setup fails

- **Date:** 2026-12-21
- **What happened:** with a failing `mktemp`, the script that tests the hooks would have committed to the real
  repository. The review caught it before it did any harm.
- **Cause:** the `cd` to the temporary directory was not checked and later commands ran in the current one.
- **Next time:** `tmp=$(mktemp -d) || exit 1`, `cd "$tmp" || exit 1` and `set -e` in the setup.
