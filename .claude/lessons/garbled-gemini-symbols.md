# The model sometimes garbles symbols in formulas

- **Date:** 2026-12-21
- **What happened:** in one of three Tutor steps `gemini-3.5-flash-lite` returned a run of Unicode combining
  characters instead of "2π". The JSON was valid, so the code did not notice.
- **Cause:** a sporadic model error. The material was clean and the same request sent again gave correct text,
  even though the temperature is 0.
- **Next time:** a valid schema does not mean valid content, so read the text of the answers. A guard in the code
  (detect and retry once) was proposed but is not done yet.
