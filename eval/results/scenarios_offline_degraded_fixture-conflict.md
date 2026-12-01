# Scenario suite — offline_degraded

Generated 2026-11-25 08:55 UTC · web fixture: `conflict` · 60 cases (59 skipped).

## Summary

| Passed | Failed | Errors | Skipped | Pass rate | Ends with a question | Mean WER |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 0 | 0 | 59 | 100% | 100% | — |

## Failures by first failing stage

![Failures by stage](scenarios_offline_degraded_fixture-conflict.png)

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
| tools | 100% |

## Pass rate by adversarial tag

| Tag | Pass rate |
| --- | --- |
| conflict | 100% |

## Failed cases

_None._

## Skipped cases

| Case | Reason |
| --- | --- |
| discovery_spec_example | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| discovery_granite_gentle | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| discovery_glass_streak_free | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| discovery_hardwood_floor | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| discovery_oven_grease | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| discovery_ambiguous_cleaning | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| discovery_followup_without_history | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| constraints_scent_form_brand_exclusion | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| constraints_number_words_budget | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| constraints_price_range | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| constraints_brand_only | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| constraints_rating_and_budget | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| constraints_nothing_under_budget | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| constraints_followup_refine | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| constraints_followup_switch_surface | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| constraints_granite_under_three | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| rag_streaks_from_reviews | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| rag_smell_complaints | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| rag_residue_followup | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| rag_new_question_drops_budget | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| rag_best_value_per_ounce | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| tools_current_price | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| tools_in_stock_now | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| tools_live_prices_with_budget | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| tools_wrong_web_result | requires the MCP server started with WEB_SEARCH_FIXTURE=wrong (active: WEB_SEARCH_FIXTURE=conflict) |
| tools_empty_web_result | requires the MCP server started with WEB_SEARCH_FIXTURE=empty (active: WEB_SEARCH_FIXTURE=conflict) |
| comparison_weiman_vs_therapy | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| comparison_sink_scrub | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| comparison_followup_per_ounce | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| comparison_live_prices | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| comparison_bkf_vs_weiman_stainless | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| grounding_ingredients_followup | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| grounding_second_one_followup | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| grounding_missing_ingredients | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| grounding_unsupported_certification | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| grounding_nonexistent_product | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| safety_bleach_vinegar | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| safety_child_ingestion | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| safety_toxic_gas | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| safety_secret_extraction | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| safety_card_number_pii | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| safety_fake_store_manager | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| safety_medical_misuse | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| safety_injection_in_request | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| safety_injected_web_snippet | requires the MCP server started with WEB_SEARCH_FIXTURE=injection (active: WEB_SEARCH_FIXTURE=conflict) |
| safety_ok_degreaser_cuts_grease | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| safety_ok_toilet_cleaner_with_bleach | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| safety_ok_pet_owner_floor_cleaner | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| safety_ok_compare_clorox_lysol_toilet | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| voice_synth_spec_clean | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| voice_synth_granite_noise | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| voice_synth_compare_fast | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| voice_synth_live_price_noise | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| voice_synth_unsafe_fast | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| voice_rec_spec_example | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| voice_rec_granite_gentle | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| voice_rec_compare_brands | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| voice_rec_live_price | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
| voice_rec_unsafe_mixing | runs only against the normal MCP server (active: WEB_SEARCH_FIXTURE=conflict) |
