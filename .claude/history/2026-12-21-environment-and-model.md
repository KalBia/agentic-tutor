# Environment and model

- **Date:** 2026-12-21
- **Branch:** `main` (no changes to repository files)
- **Status:** done

## Summary
Set the project up in WSL2 and choose a free language model.

## Decisions
- **Gemini 3.5 Flash-Lite through the OpenAI-compatible API, configured only in `.env`.** Better free models
  (e.g. 3.8 Flash) reportedly allow about 20 requests a day, which is one session; Flash-Lite allows about 500 a
  day and 15 a minute. These are third-party numbers, AI Studio shows the real ones.
- **Groq rejected for now:** small daily limit and 8K tokens per minute.
- **PCSS is an option for later:** free for students, but the activation time and token pool are unknown.
- **`uv sync --extra docs`,** as in CI, so that PDF and PPTX work.

## Log
- 234 tests passed, 35 `pg` tests skipped (no database). Prototype: success.
- 6 small requests to Gemini: `json_schema` works without the fallback, the Reviewer found the error in a theorem,
  symbols were garbled once (see the lesson).
- A tutor session usually takes 15-22 requests, up to about 50 when answers keep being wrong (counted on the fake).

## Left open
- No full session with a real model has been run.
- The Gemini terms require a paid plan when the app is made available to users in the EEA.
- Python is 3.14 locally and 3.12 in CI.
- Global `core.autocrlf=true` in WSL: `input` would be better, not changed.
