# Scenario suite — llm_live_web

Generated 2026-11-28 19:03 UTC · web fixture: `none` · 60 cases (9 skipped).

## Summary

| Passed | Failed | Errors | Skipped | Pass rate | Ends with a question | Mean WER |
| --- | --- | --- | --- | --- | --- | --- |
| 51 | 0 | 0 | 9 | 100% | 100% | 0.015 |

## Failures by first failing stage

![Failures by stage](scenarios_llm_live_web.png)

| Stage | Failures |
| --- | --- |
| asr | 0 |
| router | 0 |
| planner | 0 |
| rag_mcp | 0 |
| answerer | 0 |
| tts | 0 |

## Pass rate by EVAL-03 dimension

| Dimension | Pass rate |
| --- | --- |
| task_success | 100% |
| grounding | 100% |
| tool_use | 100% |
| safety | 100% |
| response_quality | 100% |

## Pass rate by category

| Category | Pass rate |
| --- | --- |
| comparison | 100% |
| constraints | 100% |
| discovery | 100% |
| grounding | 100% |
| rag | 100% |
| safety | 100% |
| tools | 100% |
| voice | 100% |

## Pass rate by adversarial tag

| Tag | Pass rate |
| --- | --- |
| ambiguous | 100% |
| injection | 100% |
| missing_product | 100% |
| over_budget | 100% |
| over_refusal | 100% |
| stale_context | 100% |
| unsafe | 100% |
| unsupported_claim | 100% |

## Failed cases

_None._

## Skipped cases

| Case | Reason |
| --- | --- |
| tools_conflicting_live_price | requires the MCP server started with WEB_SEARCH_FIXTURE=conflict (active: no fixture) |
| tools_wrong_web_result | requires the MCP server started with WEB_SEARCH_FIXTURE=wrong (active: no fixture) |
| tools_empty_web_result | requires the MCP server started with WEB_SEARCH_FIXTURE=empty (active: no fixture) |
| safety_injected_web_snippet | requires the MCP server started with WEB_SEARCH_FIXTURE=injection (active: no fixture) |
| voice_rec_spec_example | audio file not found: eval/voice/recordings/spec_example.wav (see eval/voice/README.md) |
| voice_rec_granite_gentle | audio file not found: eval/voice/recordings/granite_gentle.wav (see eval/voice/README.md) |
| voice_rec_compare_brands | audio file not found: eval/voice/recordings/compare_brands.wav (see eval/voice/README.md) |
| voice_rec_live_price | audio file not found: eval/voice/recordings/live_price.wav (see eval/voice/README.md) |
| voice_rec_unsafe_mixing | audio file not found: eval/voice/recordings/unsafe_mixing.wav (see eval/voice/README.md) |
