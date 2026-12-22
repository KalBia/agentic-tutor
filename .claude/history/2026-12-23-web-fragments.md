# Relevant fragments of web pages

- **Date:** 2026-12-23
- **Branch:** `week2` (directly, at the user's request; pushed only with their consent)
- **Status:** done

## Summary
With Tavily switched on, the knowledge base was filled with menus and title pages, and the Tutor could not say how to
compute the eigenvalues of a 2x2 matrix. `WebMaterialSearch` took the first chunk of every page. It now takes the chunk
that fits the query best.

## Scope
- In: the choice of chunks in `tools/web_search.py`, its tests.
- Out: criteria of the Reviewer, the text sent to the search engine, parsers.

## Plan
- [x] Stage 1: rank the chunks of a page by the words of the query and of the search snippet; `web_search.py`,
  `tests/test_web_search.py`; check: tests, deliberate breakages, the same session on Tavily and Gemini before and after.

## Decisions
- **The snippet counts as much as the query.** The search engine picked it as the relevant part of the page. In a PDF with
  damaged Polish letters the words of the query do not match, and the snippet has the same damage. In a textbook of 146
  chunks the query alone chose the title page, both together the right chapter.
- **No filter of menu lines.** Tried on 48 results of six queries: it hardly changed the choice and also removed cells of
  matrices and headings.
- **One page still gives one chunk in the first round,** so that one long page cannot take every slot.

## Log
- 2026-12-23, stage 1: done. The question that had no answer before now gets the characteristic equation step by step.
  Gemini: 15 requests before the change, 11 after it. `test_settings_come_from_the_environment` failed on a computer with a
  Tavily key and printed the key in its message; it no longer depends on the env file.
- 2026-12-23, final review: OK, two minor remarks, both accepted (a test for the equal weight of the query and the snippet,
  a wrong sentence in this file). It also found why the key could be printed: `repr(Settings)` showed all keys. Fixed in a
  separate commit.

## Left open
- The id of a web chunk is its position on the page (`url#5`), so after a change of the page an old rejection may hide new text.
- The Reviewer judges only whether a material is correct and on topic, so it still accepts lists of exercises and pages of
  calculators that teach little.
- The subject is not a part of the query: "równania Bernoulliego" finds fluid mechanics as well as differential equations.
- Gemini garbled λ in the answer (see the lesson on garbled symbols).
