# Stricter Reviewer and the subject in web searches

- **Date:** 2026-12-23
- **Branch:** `week2` (directly, at the user's request; pushed only with their consent)
- **Status:** done

## Summary
The Reviewer accepted lists of exercises and pages of calculators, because it judged only whether a material is correct and
on topic. It now also asks whether the material explains anything. The web search gets the name of the subject.

## Scope
- In: criteria for external materials (`agents/reviewer.py`), the query and the order of results (`tools/web_search.py`).
- Out: course materials (rule 7 allows only two reasons to reject them), the limit of 3 rejections, parsers.

## Plan
- [x] Stage 1: subject in the query; `web_search.py`; check: results of real searches with and without it.
- [x] Stage 2: `explains` in `ReviewAssessment`, order of candidates; check: tests, deliberate breakages, verdicts of the real
  model on 24 real candidates, a guided session on Tavily and Gemini.

## Decisions
- **The model answers `explains`, the code rejects.** A material that explains nothing is "odrzucony" and never "wymaga
  uzupełnienia", because the Researcher would have to make the explanation up.
- **Exercises and syllabuses are tried last.** Three rejections end a search (Report B), and for eigenvalues three lists of
  exercises used them up before two lectures were reached. The rule is a guess from a few words, so it changes only the order.
- **The goal first, then the subject in brackets.** With "równania Bernoulliego" fluid mechanics is gone. The subject in front
  gave more course descriptions. Words like "wykład" or "definicja, przykład" added to the query changed little.

## Log
- 2026-12-23, stages 1-2: done. Eigenvalues: 1 material accepted before the third rejection without the new order, 5 with it
  (two lectures of AGH among them). Gemini: 38 requests (24 verdicts, 14 in the session), about 40 searches in Tavily.
- 2026-12-23, final review: one important remark, three minor, all accepted. After a wider search the exercises stood in front
  again, because each answer was ordered on its own; both paths of the Researcher now put the wider answer first. `explains`
  is required, so a model that leaves it out does not pass. A question of the student went to the search engine twice.
  Tavily takes queries of 900 characters, so they are not cut.

## Left open
- A rejection is permanent for the subject (decision 5), so one wrong "explains nothing" hides a good fragment for ever.
- The verdict of the model is not stable: one list of exercises was rejected in one run and accepted in the next.
- Pages of calculators and lists numbered only "1.", "2." are not recognised by the order rule, so they still cost a rejection.
