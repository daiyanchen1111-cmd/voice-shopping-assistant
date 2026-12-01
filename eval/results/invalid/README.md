# Invalid runs

`scenarios_final*` were run on 2026-11-28 while the Gemini prepaid credits ran out
(HTTP 402 "Your prepayment credits are depleted"): 44 of the 51 executed turns lost the LLM
and fell back to the deterministic degraded path. They measure the offline fallback, not
LLM mode, so they are kept here for the record and are not read by the UI.

The valid LLM-mode result for the same code (before the final router change) is
`../scenarios_llm_live_web.md` (51 / 51, 0 degraded turns).
