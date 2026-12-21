# Working rules for this repository

A multi-agent system for self-study (AASD course). Overview: `README.md`, design and decisions:
`docs/design.md`, team plan and division of work: `docs/plan.md`. The source of truth is
Report B (`docs/AASD_ZIN2.pdf`).

## Task workflow

1. **Goal.** The user says what they want to do.
2. **Research.** Check the code, `docs/`, the history, the lessons and, if needed, library
   documentation. Briefly summarise the most important findings and risks.
3. **Scope.** Propose what is in and what is out. **STOP: wait for the user's approval.**
4. **Plan.** Create an entry in `.claude/history/` with the scope and a plan split into stages.
   Every stage has a goal, files and a way to check it, and can be committed on its own.
5. **Plan review.** Send the plan to the `reviewer` subagent in `plan` mode, correct it, then show it
   to the user together with the important review remarks. **STOP: wait for the user's approval.**
6. **Stages.** For each one: implementation, tests, subagent review in `stage` mode, fixes,
   commit, history update. Then go straight to the next stage without asking.
7. **Final review.** The `reviewer` subagent in `final` mode on the whole change. Fix the remarks,
   run all tests, close the history entry and add lessons if there are any.

Between the approval of the plan and the end, stop only when the plan turned out to be wrong, the
scope has to be exceeded, or the decision really belongs to the user.

**Trivial changes** (a typo, an obvious change in one place that does not affect how other parts
behave): no plan and no review. Change, tests, commit, a short history entry. If you are not sure
that it is trivial, take the full path.

### Review

- Always by a subagent. If the `reviewer` type is not available, use `general-purpose` and tell it to
  follow `.claude/agents/reviewer.md`. Give it the mode, the path of the history entry and the commit
  range, or say that the changes are uncommitted. Do not suggest the result.
- Check every remark in the code before applying it. Record rejected important remarks in the
  history with the reason.
- One round is enough. Ask for a second one only when the fixes changed the plan or code significantly.

## Git

- **NEVER change `main`:** no commits, merges or pushes to `main` and no merging of PRs. A human does
  that. The git hooks in `.claude/git-hooks/` (only in your shell) and `deny` in
  `.claude/settings.json` guard this too. When you see `BLOCKED`, do not work around it, tell the user.
  The local `main` may only catch up with `origin/main`, so run `git fetch origin` first.
- Do not switch to `main`. The hooks work only on branches that contain `.claude/`. Until it reaches
  `main`, create new branches from `week2`, and afterwards from `origin/main` (`--no-track`).
- On working branches commit and push on your own.
- **Exception: do not push `week2`** until the user allows it (then remove this point).
- Commits in English, following [Conventional Commits 1.0.0](https://www.conventionalcommits.org/en/v1.0.0/):
  `type(scope): description`, e.g. `feat(tools): ...`, `fix(api): ...`. Breaking change: `!` after the
  type or scope, or a `BREAKING CHANGE:` footer.
- Do not add yourself as an author or co-author of commits: no `Co-Authored-By` or similar footer.

## Code

- Comment only what is not obvious: a reason, a limitation, a pitfall, a reference to a rule from
  Report B. Do not describe what the code already shows.

## Tests

- Test our logic: rules from Report B, decisions, edge cases, error handling. Do not test frameworks,
  libraries, getters or obvious things. Do not write tests for coverage.
- A bug fix comes with a test that reproduces the bug.
- The whole suite must take less than 30 s. No real `sleep`, network or models.
- While working, run the tests related to the change, and before every commit run everything:

```bash
uv run pytest -q && uv run ruff check src tests
```

- `pg` tests need a database and `TEST_DATABASE_URL` (see `README.md`). Run them when you change
  `kb/`. If something was skipped, say so.

## Remote model APIs

- The configuration is in `.env`, which you must not read (the `guard_env.py` hook blocks it). Check the
  address and model like this:

```bash
uv run python -c "from agentic_tutor.config import Settings as S; s = S.from_env(); print(s.base_url, s.model_name)"
```

- If the address is not `localhost`, the model is remote and has limits.
- Automated tests never call a real model, they use a fake.
- With a remote model, send as many requests as the task really needs, usually up to about 50, including a
  full session (15-22 requests). Start with a single small one, do not send everything at once (the limit is
  about 15 a minute) and do not retry in a loop. Tell the user how many were used. If clearly more are
  needed, ask first.
- With a local model there is no limit.
- Never print keys (also from environment variables) or store them in the repository. Search the
  repository with `git grep`, because a plain `grep -r` and the Grep tool with a broad `glob` may also look
  into the file with the keys.
- The hook also blocks commands that only mention the name of that file, e.g. in a commit message. Then do
  not ask the user, just write "env file". To search for the name itself, use the Grep tool.
- Never rephrase a command in order to read that file anyway.

## History and lessons

- `.claude/history/`: one file per task, `YYYY-MM-DD-name.md`, following `_template.md`. Update it after
  every stage, so that interrupted work can be resumed. Add new entries to the index.
- `.claude/lessons/`: when something went wrong or can be done better next time, add a short lesson
  following `_template.md` and a line in the index. First check whether a similar one exists. Move a
  lesson that keeps coming back to the rules in this file.
- The indexes below are loaded in every session, so keep one line per entry. Read the full file when it
  concerns the current task.
- Record agreements with the user that matter for later sessions here, not in memory outside the repository.
- The repository is shared by the team: no keys or personal data.
- Everything in the repository is in English. Talk to the user in Polish.

@history/README.md

@lessons/README.md
