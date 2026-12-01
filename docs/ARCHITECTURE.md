# Architecture

How the voice shopping agent is built: the LangGraph flow, what every node does, how retrieval,
tool selection and reconciliation work, and where each requirement is implemented.
Requirement IDs refer to [`PROJECT_REQUIREMENTS.md`](PROJECT_REQUIREMENTS.md). The MCP tool
schemas are in [`MCP.md`](MCP.md), safety in [`SAFETY.md`](SAFETY.md), evaluation in
[`EVALUATION.md`](EVALUATION.md) and setup in the [`README`](../README.md).

Module paths such as `agent/graph.py` are relative to `src/shopagent/`. All thresholds below are
`Settings` fields in `src/shopagent/config.py`. The upper-case names are
the matching environment variables, for example `MIN_CANDIDATES` ↔ `Settings.min_candidates`.
Module constants (not configurable) are given with their module.

---

## 1. Overview

The assistant takes a spoken (or typed) shopping request for household cleaning products and
answers in two forms: a short spoken summary, and an on-screen answer with a comparison table and
citations. One entry point, `ShopAgentRunner.run(text | audio, thread_id, speak)`
(`agent/runner.py`), serves the Streamlit UI, the CLI and the evaluators. It runs a compiled
LangGraph `StateGraph` of 12 nodes. Language-model calls are limited to four roles: router,
planner, answerer and critic. Deterministic code around them enforces:

- the safety screen;
- the tool-use policy;
- grounding rules;
- template answers when no model is available.

All data access goes through one MCP server with two tools.

```
🎙 Voice ─▶ ASR (faster-whisper) ─▶ Router ─▶ Planner ─▶ Retriever (MCP rag.search / web.search)
        ─▶ Reconciler ─▶ Answerer ⇄ Critic ─▶ TTS (Gemini / macOS say) ─▶ 🔊
```

## 2. Component diagram

```mermaid
flowchart LR
  user(["User: voice or text"])
  subgraph UI["Streamlit UI - app/streamlit_app.py"]
    mic["Hero component - app/hero.py<br/>3D winged mic records 16 kHz WAV, text box, upload"]
    view["Answer cards: transcript, sources, steps, table, audio; Evaluation scorecards; Tools tab"]
  end
  subgraph AGENT["Agent process"]
    runner["ShopAgentRunner<br/>agent/runner.py<br/>per-thread memory"]
    lg["LangGraph StateGraph<br/>12 nodes - agent/graph.py"]
    gateway["LLM gateway<br/>agent/llm_gateway.py"]
    asr["faster-whisper small.en<br/>voice/asr.py"]
    tts["TTS: Gemini, fallback macOS say<br/>voice/tts.py"]
    toolbox["MCPToolbox<br/>mcp_client.py"]
  end
  subgraph MCPS["MCP server shopagent-tools - streamable HTTP or stdio"]
    rag["rag.search<br/>mcp_server/rag_tool.py"]
    web["web.search<br/>TTL cache + token bucket<br/>mcp_server/web_tool.py"]
  end
  index[("Chroma bge-small + BM25<br/>data/index/")]
  tables[("products.parquet<br/>reviews.parquet")]
  serper[("Serper API, or Gemini<br/>Google Search grounding")]
  llm[("LLM provider<br/>Gemini, OpenAI, Anthropic or Ollama")]
  logs[("logs/runs/RUN_ID.json<br/>logs/prompts.jsonl<br/>logs/tool_calls.jsonl")]

  user --> mic --> runner
  runner --> lg
  lg --> asr
  lg --> gateway --> llm
  lg --> toolbox
  toolbox -- "list_tools / call_tool" --> rag
  toolbox -- "call_tool" --> web
  rag --> index
  rag --> tables
  web --> serper
  lg --> tts
  runner --> view
  runner -.-> logs
  gateway -.-> logs
  rag -.-> logs
  web -.-> logs
```

| Component | Process | Notes |
|---|---|---|
| Streamlit UI | `make app` | Three tabs: Assistant (the 3D-mic hero, then the answer cards), Evaluation, Tools and logs. One shared runner per server process. The hero sends a request as a component trigger; the app stores it, reruns, runs the turn before mounting the hero again, so the mic keeps its thinking animation meanwhile |
| Agent (runner + graph) | inside the UI, CLI or evaluator process | `build_runner()` wires the gateway, toolbox, ASR and TTS from `Settings` |
| MCP server | `make mcp` (HTTP on `MCP_HOST:MCP_PORT`, path from `MCP_URL`) with the default `MCP_MODE=http`, or the same server in-process over the SDK's in-memory transport with `MCP_MODE=inprocess` | The index loads once at start-up (`--warmup`, on by default) |
| Index | files under `data/index/` | Built by `make index`: Chroma, BM25, the brand vocabulary `brands.json` and `manifest.json`, whose `index_version` every `rag.search` result echoes |

## 3. The LangGraph

### 3.1 Graph (generated)

Output of `python -m shopagent graph --mermaid` (`render_mermaid()` in `agent/graph.py`). This is
LangGraph's own `draw_mermaid()` of the compiled graph, so it always matches the code. Dotted
edges are conditional and carry the label returned by the routing function.

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	transcribe(transcribe)
	router(router)
	safety_response(safety_response)
	clarify(clarify)
	scope_response(scope_response)
	planner(planner)
	retriever(retriever)
	reconciler(reconciler)
	answerer(answerer)
	critic(critic)
	fallback_answer(fallback_answer)
	synthesize(synthesize)
	__end__([<p>__end__</p>]):::last
	__start__ -. &nbsp;text&nbsp; .-> router;
	__start__ -. &nbsp;audio&nbsp; .-> transcribe;
	answerer -. &nbsp;draft&nbsp; .-> critic;
	answerer -. &nbsp;no_draft&nbsp; .-> fallback_answer;
	clarify --> synthesize;
	critic -. &nbsp;revise&nbsp; .-> answerer;
	critic -. &nbsp;fallback&nbsp; .-> fallback_answer;
	critic -. &nbsp;pass&nbsp; .-> synthesize;
	fallback_answer --> synthesize;
	planner --> retriever;
	reconciler --> answerer;
	retriever -. &nbsp;too_few_candidates&nbsp; .-> planner;
	retriever -. &nbsp;enough_candidates&nbsp; .-> reconciler;
	router -. &nbsp;needs_clarification&nbsp; .-> clarify;
	router -. &nbsp;product_intent&nbsp; .-> planner;
	router -. &nbsp;unsafe&nbsp; .-> safety_response;
	router -. &nbsp;out_of_scope&nbsp; .-> scope_response;
	safety_response --> synthesize;
	scope_response --> synthesize;
	transcribe -. &nbsp;low_confidence&nbsp; .-> clarify;
	transcribe -. &nbsp;transcribed&nbsp; .-> router;
	synthesize --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

Every node is a `(state, deps) -> partial state` function in `agent/nodes/`. The `@traced`
decorator (`agent/trace.py`) times each node and appends one `StepLog` entry
(`node, started_at, duration_ms, summary, detail`) to `trace`, so no node can skip the execution
log (ORCH-13).

### 3.2 Nodes

"LLM role" is the `ModelRole` passed to `Settings.model_for(role)`. "Deterministic" means no
model call.

| Node | Responsibility | LLM role / deterministic | Key rules and thresholds |
|---|---|---|---|
| `transcribe` | Speech → `Transcript` (text, segment timestamps, confidence) | Deterministic (local Whisper model) | Low confidence if the text is empty, `avg_logprob < -1.0` or `no_speech_prob > 0.6` (`is_low_confidence`, `MIN_AVG_LOGPROB`, `MAX_NO_SPEECH_PROB` in `voice/confidence.py`, shared with the routing function). Empty audio skips ASR; no recognizer or an ASR exception gives an empty transcript, which counts as low confidence |
| `router` | Safety screen, intent (7 classes), constraints, follow-up mode | Rules first; then `router` model with structured output `RouterOutput`; rule parser when no model | 1. `safety.assess_input` runs **before** any model; a hit ends routing as `unsafe` with empty constraints. 2. A model `unsafe` label is honoured. 3. A budget and `needs_live` the model missed are backfilled from `rules.parse_constraints`. 4. Sets `followup` (`none` / `reference` / `refine`) and merges the remembered constraints (§3.5). The rule parser finds brands with the catalog vocabulary (`brands.load_vocabulary`) |
| `safety_response` | Refusal + safe advice + emergency contact + official sources | Deterministic template (`prompts/safety_response.md` + `resources/safety_kb.yaml`) | Wording per `SafetyCategory`; Poison Control 1-800-222-1222 or the 988 crisis line, depending on the category. See [`SAFETY.md`](SAFETY.md) |
| `clarify` | Exactly one clarifying question | Deterministic; uses the router model's `clarifying_question` only for ambiguous requests | Fixed questions from `prompts/clarify.md` for low-confidence audio, a follow-up without history, and ambiguous requests when no model is available |
| `scope_response` | Explains what the assistant can do | Deterministic template (`templates.scope_answer`) | — |
| `planner` | Round 1: choose tool calls. Later rounds: relax the plan | Round 1: `planner` model with `bind_tools` over the discovered MCP tools, or `policy.default_plan(…, intent=)` without a model. Later rounds: deterministic `policy.relax` | `policy.enforce_plan(…, intent=)` always runs (§5): rag-first, hard filters from constraints, one catalog call per compared brand, web only when justified, at most `MAX_TOOL_CALLS` = 6 calls per turn, `k` default `TOP_K` = 5 (clamped to `RAG_MIN_K`–`RAG_MAX_K` = 1–20) |
| `retriever` | Execute the plan over MCP; assemble `Evidence` | Deterministic | Calls run concurrently (`MCPToolbox.call_many`), capped at the calls left of `MAX_TOOL_CALLS`. Each catalog call's hits are re-ranked (surface-title boost `policy.TITLE_MATCH_BOOST` = 0.02, then the user's `sort_by`: price / rating / value) and several calls are merged round-robin (`policy.interleave`). Earlier rounds' products stay first. Follow-ups use the shown products according to `followup` (§3.5). One over-budget peek when the loop is exhausted (§4). Tool failures become records, never exceptions |
| `reconciler` | Match live web offers to catalog products; flag price conflicts | Deterministic (`agent/reconcile.py`) | Only the first `CITABLE_WEB_RESULTS` = 3 web results. Brand agrees, `token_set_ratio ≥ MATCH_THRESHOLD` (85), sizes within 10% (`SIZE_TOLERANCE`); conflict if the price differs by more than `CONFLICT_THRESHOLD_PCT` (0.15). See §6 |
| `answerer` | Grounded, cited `DraftAnswer`; revision with critic feedback | `answer` model, structured output `DraftAnswer` | Evidence only (`presentation.evidence_json`: the top `TOP_K` products, the over-budget products, `retrieval_notes` with `relaxed_filters` / `live_web_status`, and the first 3 web results inside `<untrusted_web_results>`). Spoken text ≤ `SPOKEN_MAX_WORDS` (40) and ends with a question. Skipped (`draft=None`) in degraded mode, when the catalog failed, or when there is no evidence |
| `critic` | Check the draft | Deterministic rules (`agent/critic_rules.py`) first; the `critic` model runs **only if no rule raised an error** | Passes when no issue has `error` severity. Rules: `unknown_citation`, `uncited_recommendation`, `unsupported_number`, `over_budget`, `unsupported_claim`, `spoken_too_long`, `missing_follow_up` (warning), checked per sentence against the sources that sentence cites. See [`SAFETY.md`](SAFETY.md) §5 |
| `fallback_answer` | Always-grounded template answer | Deterministic (`agent/templates.py`) | Catalog failure: `unavailable_answer`. A `reference` turn that points at exactly one shown product (`policy.resolve_references`, e.g. "What's the current price of the top one?"): `reference_answer`, that product's catalog line (plus its live price cited `[web:n]` when an offer matched), ending with "Would you like more details or other options?". Otherwise `fallback_answer` (§4, §6). Runs the critic rules on its own output; sets `fallback_used=True` |
| `synthesize` | Final answer, comparison table, citations, notices, warnings, audio | Deterministic + TTS engine | Table: up to 3 products (recommended first; in a comparison the best product of every compared brand, `presentation.compared_brands` / `select_products`) + up to 3 flagged over-budget rows. Appends retrieval notices (live prices unchecked, no live listings, relaxed filters) and "do not mix" warnings for the products in the table. Spoken notices are always spoken first; when they do not fit `SPOKEN_MAX_WORDS` (36 spoken words), the draft's spoken sentences are dropped from the end and its closing question stays (`templates.finalize_answer`). A TTS failure keeps the text answer |

### 3.3 Edges and routing

Routing functions are pure functions of the state and settings (`agent/graph.py`). They return the
edge labels shown in the graph.

| From | Routing function | Label → target | Condition |
|---|---|---|---|
| `START` | `route_entry` | `audio` → `transcribe` | `audio_in` is set |
| | | `text` → `router` | otherwise |
| `transcribe` | `route_after_transcribe` | `low_confidence` → `clarify` | `is_low_confidence(transcript)` |
| | | `transcribed` → `router` | otherwise |
| `router` | `route_after_router` | `unsafe` → `safety_response` | `intent == "unsafe"` |
| | | `needs_clarification` → `clarify` | `intent == "ambiguous"`, or `followup_refine` with no `last_products` |
| | | `out_of_scope` → `scope_response` | `intent == "out_of_scope"` |
| | | `product_intent` → `planner` | `product_search`, `compare`, `product_question`, or `followup_refine` with history |
| `planner` | — | → `retriever` | always |
| `retriever` | `route_after_retriever` | `too_few_candidates` → `planner` | `policy.should_replan`: found < `MIN_CANDIDATES` (3) **and** rounds < `MAX_RETRIEVAL_ROUNDS` (2) **and** calls used < `MAX_TOOL_CALLS` (6) **and** a soft filter is left to relax. Never when `catalog_error` is set or `followup == "reference"` |
| | | `enough_candidates` → `reconciler` | otherwise |
| `reconciler` | — | → `answerer` | always |
| `answerer` | `route_after_answerer` | `draft` → `critic` | a draft was written |
| | | `no_draft` → `fallback_answer` | no model / catalog down / no evidence / model failed |
| `critic` | `route_after_critic` | `pass` → `synthesize` | `critic.passed` |
| | | `revise` → `answerer` | `revisions < MAX_REVISIONS` (1); the issues go back as `<critic_feedback>` |
| | | `fallback` → `fallback_answer` | failed again |
| `safety_response`, `clarify`, `scope_response`, `fallback_answer` | — | → `synthesize` | always |
| `synthesize` | — | → `END` | always |

The graph is compiled with `recursion_limit = 50` (`agent/runner.py`). The loops are bounded:
retrieval by `MAX_RETRIEVAL_ROUNDS`, and revision by `MAX_REVISIONS`.

### 3.4 State

`AgentState` (`agent/state.py`) is a `TypedDict`. Nodes return partial updates. `tool_calls`,
`trace` and `errors` are append-only (`operator.add` reducers); every other key is overwritten.

| Group | Keys | Set by |
|---|---|---|
| Turn input | `run_id`, `thread_id`, `speak`, `user_text`, `audio_in`, `transcript` | runner; `transcribe` sets `transcript` and `user_text` |
| Conversation memory | `history`, `last_products`, `last_constraints` | runner, from `ConversationMemory` |
| Routing | `intent`, `constraints`, `followup` (`FollowupMode`: `none` / `reference` / `refine`), `safety`, `clarifying_question` | `router` |
| Planning and retrieval loop | `plan`, `retrieval_rounds`, `evidence`, `catalog_error`, `live_status`, `offers` | `planner`, `retriever`, `reconciler` |
| Answer and critique loop | `draft`, `feedback`, `revisions`, `critic`, `fallback_used` | `answerer`, `critic`, `fallback_answer`, branch nodes |
| Response | `final`, `table`, `citations`, `audio_path`, `audio_seconds` | `synthesize` |
| Audit and mode | `tool_calls`, `trace`, `errors` (append-only), `degraded` | every node |

**Multi-turn memory.** `ShopAgentRunner` keeps its own lock-protected `ConversationMemory` keyed
by `thread_id`, rather than a LangGraph checkpointer. Each thread stores:

- the last 12 history turns (`MAX_HISTORY_TURNS`), stored redacted (`logging_utils.redact`);
  when the turn was unsafe (intent `unsafe` or `safety.is_unsafe`), the user's text is replaced
  by `WITHHELD_MESSAGE` ("[Message withheld: the safety screen refused this request.]");
- the products shown in the last table, in table order (`last_products`; a turn without a
  table keeps the previous ones);
- the constraints of the last search-type turn (`last_constraints`; `product_search`,
  `compare`, `product_question`, `followup_refine`). A `reference` turn keeps the constraints
  of the search that produced the shown products.

The router model sees the last 6 turns (`HISTORY_TURNS` in `agent/llm_gateway.py`). Every turn's
`AgentResult` is written, redacted, to `logs/runs/<run_id>.json`.

### 3.5 Follow-ups

`nodes/router._with_previous` decides how a turn uses the products shown last and stores the
result in `AgentState.followup`. A turn follows up when its intent is `followup_refine` or
`product_question`, or when `rules.refers_to_previous` matches ("those", "the two cheapest" …).

| `followup` | When | Constraints | Retrieval and answer |
|---|---|---|---|
| `none` | Not a follow-up; no remembered search; a `product_question` that names a brand or product (`product_refs`, `brands`) not among the shown products (`policy.refers_to`); or nothing was shown | This turn's own (merged with the remembered ones only when the turn follows up but nothing was shown). Nothing is inherited for a question about an unshown brand | A fresh request |
| `reference` | A follow-up that is a `product_question`, names a position (`rules.ordinal_positions`: first … fifth, 1st … 5th, top, last), or neither asks for alternatives nor brings new search words and keeps the filters | `previous.merged_with(current)`; `product_refs` get the titles of the referenced products (`policy.resolve_references`: positions in table order, then cheapest / most expensive / best-rated) | Planned calls still run (a web call stays usable), but the evidence is the shown products only: named ones first (`policy.reference_order`), those within the budget ranked by `sort_by`, those outside it as over-budget rows. No relaxation, no over-budget peek. Memory keeps the remembered search. One referenced product → `templates.reference_answer` |
| `refine` | A follow-up that asks for other products (`rules.asks_for_alternatives`: cheaper, other, another, alternative, instead, similar …), names new search words (`rules.has_search_need`), or changes a filter | `previous.merged_with(current)` | A new search: the new hits first, then the shown products that still match one of this round's catalog filters (`policy.matches_filters`) |

`Constraints.merged_with` keeps a remembered field unless the new turn sets it; `needs_live`,
`sort_by` and `product_refs` always come from the new turn. `rules.clears_budget` ("no budget",
"no price limit", "without a budget", "any price (is fine)", "the price doesn't matter
(anymore)", "money is no object", "regardless of price") clears an inherited budget unless the
same turn states a new one. Tests: `tests/agent/test_followups.py`.

## 4. Agentic retrieval loop

```
planner (round 1) ─▶ retriever ──found ≥ 3──▶ reconciler
        ▲                │
        └── relax one ◀──┘ found < 3, rounds < 2, calls < 6, a soft filter left
            soft filter        └─ loop exhausted and still < 3: one over-budget peek
```

| Aspect | Behaviour (code) |
|---|---|
| Hard filters | `price_max`, `price_min`, `brands`, `exclude_brands` (`policy.HARD_FILTERS`). They always come from the router's constraints and are **never relaxed**, even when a model lists them in `relaxation_order` |
| Filter source | Every filter of a `rag.search` call comes from the router's constraints (`policy._call_filters`); a filter the user did not ask for stays unset. The planner model chooses the tools, the query text and `k`, and may only narrow within the request: a subset of the constraint brands (one call per compared brand) or another surface the user named. In the first live Gemini run the planner added `subcategory: "countertop cleaner"` and `item_form: "spray"` to a granite request and found nothing (`test_planner_cannot_invent_filters_the_user_did_not_ask_for`) |
| Soft filters | `eco`, `rating_min`, `subcategory`, `surface`, `item_form` (`policy.SOFT_FILTERS`). `policy.NEVER_RELAXED` = {`surface`}: the surface is what the user wants to clean, so an off-surface product is no alternative (`test_relax_never_drops_budget_brand_or_surface`, `test_requested_surface_is_never_relaxed`) |
| Relaxation order | `Plan.relaxation_order` (default `eco → rating_min → subcategory → surface`), then any other soft filter; `surface` is skipped, so the effective default is `eco → rating_min → subcategory → item_form`. Only a filter that is actually set on a `rag.search` call counts. One filter is dropped per round from every catalog call (`policy.relax`); `Plan.relaxed` lists every dropped filter |
| Bounds | At most `MAX_RETRIEVAL_ROUNDS` = 2 retrieval rounds per turn, so with the defaults at most one filter is relaxed. The loop also stops when the tool-call budget is used up, and never runs for a `reference` follow-up |
| Relaxed results | Added after the stricter round's products, so strict matches stay first (`test_relaxation_keeps_the_strict_round_products_first`) |
| Web calls in later rounds | Not repeated: the relaxed plan holds catalog calls only, and the earlier web results stay in the evidence |
| Minimum candidates | `MIN_CANDIDATES` = 3 products in `evidence.products`, i.e. matching every filter of the round (for a `refine` follow-up, including the shown products that still match) |
| Over-budget peek | When the loop cannot continue and fewer than 3 products were found, one extra `rag.search` runs: the first catalog call without its price filters, widened back to every constraint brand, every other filter (surface included) kept, `k = 3` (`policy.over_budget_call`, `OVER_BUDGET_K`). This needs a budget, a working catalog and a free tool call; never for a `reference` turn. Results outside the budget go to `evidence.over_budget`. They appear as flagged table rows and as "Alternative (slightly over / over your $X budget)" lines, and the critic's `over_budget` rule blocks recommending them |
| Transparency | Every round is a `StepLog` (`replan (round 2): Relaxation round 1: dropped the 'eco' filter.`). `templates.retrieval_notices` adds "No product matched every filter, so I relaxed the eco-attribute filter: the products shown are alternatives." and speaks "I couldn't find an exact match for <first 6 words of the search text> under $15, so these are alternatives."; the template heading says "Here are three alternatives …" and the answerer gets `retrieval_notes.relaxed_filters` (`prompts/answerer.md` rule 5) |
| Catalog failure | If every `rag.search` call fails, `catalog_error` is set, there is no relaxation, and the `fallback_answer` says the catalog is temporarily unavailable, with the technical reason |

**Template answer** (`templates.fallback_answer`, used without a model or after a second critic
failure):

| Part | Rule |
|---|---|
| Picks | Up to 3 products within the budget, judged on the effective price (§6); in a comparison the best in-budget product of every compared brand is always included (`presentation.select_products`) |
| Alternatives | The products outside the budget, nearest to the budget bound first, up to 3 lines: "Alternative (slightly over your $15 budget): … [amz23:…]." "Slightly" only within `SLIGHTLY_OFF_BUDGET_PCT` = 15% of the bound; a minimum-only budget gives "(slightly) below your $X minimum", never "over" |
| Nothing in budget | "I couldn't find a catalog match within your $X budget. The closest options are: …"; spoken "Nothing in the catalog fits under $X. The closest is … at $Y. Would you like me to widen the search?" |
| Comparison | Heading "Comparing A and B within your $X budget:"; "No B product within your $X budget came up in the catalog search." for a compared brand without a product |
| Live listings | Up to 2 unmatched web results: "Live listing outside the catalog: … [web:n]." |
| Spoken | Summary + "My top pick is <short title> at <effective price> with <rating> stars." + one question, fitted to 36 spoken words (`text.fit_spoken`; the summary is dropped before the top pick) |

## 5. Planning and tool selection

1. **Discovery.** `planner` calls `MCPToolbox.list_tools()` (MCP `tools/list`; cached per toolbox;
   `list_tools(refresh=True)` discovers again, as the UI's "Check again" does).
   Each tool becomes a `ToolSpec(name, llm_name, description, input_schema)`. The descriptions come
   from `prompts/tool_instructions.md` through the server. If discovery fails, the planner records
   the error and uses the default plan.
2. **Function calling.** `LangChainGateway.plan` binds one OpenAI-style function per discovered
   tool (`tool_schema(spec)`) with `bind_tools`. It sends `prompts/system.md + planner.md` plus
   `<user_message>`, `<constraints>` and `<context>` (intent, `max_tool_calls`, the previous
   turn's top 3 products). `parse_plan` keeps only calls to discovered, known tools; the reply text
   becomes `plan.rationale`.
3. **Schema sanitising for Gemini** (`sanitize_tool_schema`, LLM-06):

   | Step | Effect |
   |---|---|
   | `$ref` into `$defs` / `definitions` | Inlined; cyclic or external refs become `{"type": "object"}` |
   | `anyOf` / `oneOf` with `null`, type lists such as `["number", "null"]` | Collapsed to the first concrete type + `nullable: true` |
   | `allOf` | Merged into its first concrete member |
   | Any keyword outside `type, description, enum, format, nullable, properties, required, items, minimum, maximum, minItems, maxItems, minLength, maxLength, pattern` | Dropped (`additionalProperties`, `title`, `default`, `exclusiveMinimum` …) |
   | `required` | Filtered to the properties that remain |

4. **Policy enforcement** (`policy.enforce_plan`, applied to the model's plan and to the default
   plan alike):

   | Invariant | Implementation |
   |---|---|
   | Catalog first | `rag.search` calls are placed first; if the model proposed none, the default catalog calls are added |
   | One search per compared item | For intent `compare` with two or more constraint brands, one `rag.search` per brand (`filters.brands = [brand]`); with two or more `product_refs` instead, one per named product (`query = ref`) (`test_compare_default_plan_searches_each_brand`, `test_compare_default_plan_searches_each_named_product`). Otherwise one call. The retriever merges the calls round-robin (`policy.interleave`) |
   | Hard filters never invented or lost | Proposed filters are validated field by field (invalid values dropped); then budget and brand filters are overwritten from the constraints, even when unset (`test_policy_drops_invented_budget`); soft constraints are added when set. A call may narrow the brand filter to a subset of the constraint brands (one call per compared brand), never widen or invent it (`test_enforce_plan_keeps_per_call_brand_subsets`) |
   | Web only when justified | `web_reason()`: `needs_live`, or an ingredient / SDS question (`INGREDIENT_PATTERN`) about a product whose ingredients are unknown. Otherwise model-proposed `web.search` calls are removed; if web is needed but was not proposed, a call is synthesised (`mode=shopping` with the referenced product's title, or the search text, for live prices; `mode=web`, "<title> ingredients" for ingredients) |
   | Argument hygiene | `k` clamped to `RAG_MIN_K`–`RAG_MAX_K` = 1–20 (default `TOP_K`), `num` to `WEB_MIN_NUM`–`WEB_MAX_NUM` = 1–10 (default `WEB_DEFAULT_NUM` = 5); the same `schemas.py` bounds define the MCP argument schemas. `mode` coerced to `shopping` or `web`; an empty catalog query is replaced by the search text / product references / previous top product / "household cleaner", an empty web query by "household cleaner" |
   | Bounded | Exact duplicates removed; at most `MAX_TOOL_CALLS` calls, with room kept for at least one catalog call |

   `needs_live` comes from the router model, OR-ed with `rules.LIVE_PATTERN`: "in stock", "out of
   stock", "availability" or "live price(s)" anywhere, or a time word (right now, now, today,
   current(ly), latest, this week, at the moment) in the same sentence as a price or stock word
   (price, pricing, cost, how much, deal, on sale, offer, stock, available, sell …). "Clean my oven
   today" does not trigger a paid search. The planner step's trace detail records
   `discovered_tools`, the `proposed` calls and the enforced `plan`.
5. **Tool-name mapping.** MCP names keep the dots the brief requires (`schemas.RAG_TOOL`,
   `WEB_TOOL`, `TOOL_NAMES`). LLM providers such as OpenAI reject dots in function names, so:

   | MCP tool | LLM function | Mapping |
   |---|---|---|
   | `rag.search` | `rag_search` | `schemas.to_llm_tool_name` (dot → underscore) / `schemas.to_mcp_tool_name` |
   | `web.search` | `web_search` | same; `MCPToolbox.call` accepts either form |

Tool schemas, results, caching and rate limits are documented in [`MCP.md`](MCP.md).

## 6. Live / private reconciliation

`reconcile(products, web_hits, MATCH_THRESHOLD, CONFLICT_THRESHOLD_PCT)` runs over in-budget and
over-budget catalog products and the first `CITABLE_WEB_RESULTS` = 3 web results
(`agent/reconcile.py`). Those three are the only results the answer model sees and may cite, and
the only ones the critic, the citations and the table accept; the same constant is used
everywhere. Web results keep their position, so `web:n` is the n-th result.

| Rule | Detail |
|---|---|
| Brand | The catalog brand (normalised) must appear in the web title or source; products without a brand pass |
| Size | Pack sizes parsed with the catalog's `data.units.parse_size` (catalog `size_text`, else title; web title) must be within 10% of the larger one when both parse and are of the same kind (count vs volume/weight), so 355 ml matches 12 fl oz |
| Title | `rapidfuzz.fuzz.token_set_ratio` of normalised titles ≥ `MATCH_THRESHOLD` (85); the best-scoring product wins |
| Conflict | `|live − catalog| / catalog > CONFLICT_THRESHOLD_PCT` (0.15) → `ReconciledOffer.conflict = True` |
| Unmatched results | Never receive a catalog `doc_id`; shown as "Live listing outside the catalog: … [web:n]" |
| Effective price | `effective_price`: the live price when the user asked for live information (`needs_live`) and a matched offer has a price, else the catalog price. It is the one price used for the budget: the critic's `over_budget` rule, the table's over-budget flag and the template picks, alternatives and spoken prices |

How a live price and a conflict reach the user:

| Surface | Presentation |
|---|---|
| Answer text (template pick) | Catalog line, then "Live price at Walmart: $13.49 [web:1], 35% different from the catalog price — check the store before buying." |
| Answer text (template alternative) | "$13.49 live at Walmart [web:1], catalog $9.99" |
| Spoken (template) | The effective price only: "… at a live price of $13.49 …" |
| Answer text (model) | `prompts/answerer.md` rule 3: a live price is cited with its `[web:n]` in the same sentence; for a conflict both prices with sources and dates, e.g. "The catalog lists $9.99 [amz23:B004SC2G9O], but Walmart shows $13.49 today [web:1]." |
| Comparison table | `Live price` column, `Source = catalog+live`, both citations, `price_conflict` flag |
| UI notice | "Price conflict for …: catalog $9.99 (2023) vs live $13.49 at Walmart [web:1], 35% higher." (`view_models.price_conflict_messages`) |
| Critic | A web result's facts are its price and the catalog-vs-live difference of its matched offer. A live price next to an `[amz23:…]` id alone fails `unsupported_number`; an uncited sentence naming the product may state it ([`SAFETY.md`](SAFETY.md) §5) |

The deterministic fixture `WEB_SEARCH_FIXTURE=conflict` reproduces this case: All-Clad, $9.99
catalog vs $13.49 live.

## 7. Hybrid retrieval

`HybridRetriever.search(query, filters, k)` (`retrieval/hybrid.py`) sits behind `rag.search`:

| Step | Detail |
|---|---|
| 1. Filter resolution | Brands: normalised with `brands.brand_key` (case, spacing, hyphens, dots, apostrophes; the catalog's `brand_lc`), then equal, word prefix or `fuzz.ratio ≥ 90`. Subcategory: exact subcategory, exact leaf category, fuzzy subcategory, then fuzzy category (`token_sort_ratio ≥ 88`). An unknown name is kept verbatim, so it matches nothing and the relaxation loop can drop it. Item forms are mapped to their canonical form |
| 2. Hard filters | The same `FilterSpec` becomes a Chroma `where` (`$gte/$lte` on price and rating, `$in/$nin` on `brand_lc`, equality on subcategory/category/`item_form_lc`, boolean `eco_<attr>` / `surface_<surface>` columns) **and** a pandas mask for BM25. Every candidate comes from the mask, so a product that violates a filter is never returned |
| 3. Dense | bge-small (`EMBEDDING_MODEL` = `BAAI/bge-small-en-v1.5`, 384-d, cosine), top 30 (`DENSE_TOP_N`) |
| 4. Sparse | BM25 (`rank_bm25`) over the allowed candidates, top 30 with score > 0 (`SPARSE_TOP_N`) |
| 5. Fusion | Reciprocal rank fusion, `Σ 1/(60 + rank)` (`RRF_K = 60`), scaled so the best score is 1.0 |
| 6. Rerank (optional) | `USE_RERANKER=1`: `RERANKER_MODEL` = `cross-encoder/ms-marco-MiniLM-L-6-v2` rescores the top 30 fused hits, keeps `max(10, k)`, and min-max scales them |
| 7. Final score | `0.7 · relevance + 0.2 · Bayesian rating + 0.1 · value`. Bayesian rating: `((50·mean + n·rating)/(50 + n) − 1)/4`. Value: within-subcategory percentile of `price_per_oz` (cheaper is better), else `price_per_count`, else 0.5 |
| Dense mode | `mode="dense"` (evaluation baseline): no BM25, no RRF; relevance is the cosine similarity |
| Blank query | Relevance 1.0 for every allowed product, so ranking is by rating and value only |
| Output | `RagSearchResult{results: ProductHit[≤k], applied_filters, total_candidates, index_version}`; each hit carries up to 3 features and 3 review snippets |

The index documents (`src/shopagent/data/index.py`) contain title, brand, category, features (≤ 800 characters)
and two review snippets. Chroma metadata holds scalars only, so list attributes are flattened
into boolean columns.

## 8. Data pipeline (summary)

Full rationale and profiling are in [`DATA_PLAN.md`](DATA_PLAN.md). The executed pipeline, with
every number, is [`notebooks/01_data_ingestion.ipynb`](../notebooks/01_data_ingestion.ipynb).
The commands are `make data preprocess index`.

| Source | Records (`data/manifest.json`) | Licence |
|---|---|---|
| Amazon Reviews 2023, Health & Household metadata filtered to "Household Cleaning" | 20,998 products | research use; cite Hou et al. 2024 (arXiv:2403.03952) |
| Amazon Reviews 2023 reviews of those products | 1,221,121 reviews | same |
| EPA CPDat v4.0 cleaning-product compositions | 111,972 rows, 12,504 products | CC0 |

| Stage | Rule (code) | Result (notebook) |
|---|---|---|
| Usable product | title, numeric price, average rating, `rating_number ≥ 10` (`MIN_RATING_COUNT`), features or description (`preprocess.is_usable`) | 20,998 → 10,010 (price) → 8,217 (≥ 10 ratings) → **7,563** |
| Brand | `details.Brand`, else `store` | 99.9% coverage |
| Subcategory | 4th category level, else 3rd (`enrich.subcategory`) | 15 subcategories |
| Eco attributes / surfaces | structured `Material Feature` / `Surface Recommendation` + conservative keywords, negations ignored | eco 33.9%, surfaces 70.9% |
| Ingredients | Amazon text first (`amazon_text`, `enrich.extract_ingredients`): `Ingredients:` lists that read like substance lists, plus a key-ingredient lexicon. Mentions that do not state the product's own composition are skipped: negation scopes ("no …", "contains neither bleach nor chlorine", "contains no phenols, ammonia", "0%"), comparisons ("than bleach"), usage / compatibility ("combined with bleach", "safe to use with bleach"), other products ("products that contain bleach"), "-free" / "alternative" or a non-ingredient sense ("bleach stains") after the term, and "Contains Bleach: No" fields; bleach and ammonia also need the title or a positive cue ("with bleach"). Else a validated CPDat match (`epa_cpdat`, keeps the SDS URL): score ≥ 90, ≥ 2 non-brand title words, compatible product family, no title contradiction (`enrich.cpdat_match_is_valid`) | 1,424 (18.8%) + 492 (6.5%) = **1,916 (25.3%)**; an entry naming bleach in 122 products, ammonia in 41 (scan of `products.parquet`) |
| Units | ml ÷ 29.5735, 1 L = 33.814, 1 gal = 128, 1 qt = 32, 1 pt = 16 fl oz; 1 lb = 16, 1 kg = 35.274 oz, g ÷ 28.3495; fl oz and oz kept distinct; wipes/pads/tablets as counts; "Pack of N" multiplies (`src/shopagent/data/units.py`) | `price_per_oz` 80.7%, `price_per_count` 6.9% |
| Review snippets | ≤ 6 per product (3 × ≥ 4★, 2 × ≤ 2★, 1 × 3★), ≥ 50 characters, ranked by helpful votes, cut to 300 characters | 31,631 snippets for 7,355 products |
| Brand vocabulary | `data/index/brands.json` (`index.write_brand_vocabulary`): every catalog brand with ≥ 3 products (`brands.MIN_BRAND_PRODUCTS`), grouped by `brand_key`, minus placeholders and everyday words (`brands.GENERIC_BRAND_KEYS`); brands the catalog also uses as lower-case words are matched only when capitalised. The router merges it with the built-in `FALLBACK_BRANDS` (`brands.load_vocabulary`) | 560 brands (`n_brands`) |
| Index | Chroma + BM25 + brand vocabulary + manifest (`data/index/manifest.json`) | 7,563 documents, `index_version c846dbd4-20261125T085110Z` |

## 9. Model-agnostic layer

| Aspect | Implementation |
|---|---|
| Factory | `llm.build_chat_model(settings, role, model=None)` → `langchain.chat_models.init_chat_model(model or model_for(role), model_provider=LLM_PROVIDER, …)` |
| Providers | `google_genai` (default), `openai`, `anthropic`, `ollama`. The non-default integrations are the optional extra `providers` in `pyproject.toml` |
| Environment | `LLM_PROVIDER`, `LLM_MODEL` (default `gemini-3.5-flash-lite`), `LLM_FALLBACK_MODELS` (Gemini default `gemma-4-26b-a4b-it`; `none` disables), `LLM_REQUESTS_PER_MINUTE` (unset; a client-side `InMemoryRateLimiter` per model name, shared by every role, evenly spaced), `LLM_TEMPERATURE` (0.1), `LLM_TIMEOUT_S` (15), `LLM_MAX_RETRIES` (1), `GOOGLE_API_KEY` (alias `GEMINI_API_KEY`), `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `OLLAMA_BASE_URL`. Timeout and retries are passed to the provider client (not for Ollama); for `google_genai` the value is sent as `LLM_MAX_RETRIES + 1` attempts, because langchain-google-genai 4.x treats `max_retries` as total attempts (1 = no retry), and the Google SDK then backs off on 408/429/5xx |
| Empty values | `env_ignore_empty=True`: a `KEY=` line in `.env` or the environment counts as not set (the default applies), and a blank API key counts as no key (`Settings._empty_secret_is_unset`; `test_empty_keys_count_as_unset`) |
| Per-role overrides | `ROUTER_MODEL`, `PLANNER_MODEL`, `ANSWER_MODEL`, `CRITIC_MODEL` (`Settings.model_for`) |
| Model fallback | `Settings.model_chain(role)` = the role's model, then the fallbacks (deduplicated). `LangChainGateway._invoke` moves a call to the next model on any provider error (503 overload, 429 quota, timeout); models are built lazily once per (role, name). On the free tier the flash models were often overloaded or took > 20 s per call, which is why the default is a lite model. The fallback is a different model (Gemma 4, which accepts the same structured-output and tool schemas: `tests/agent/test_llm_gateway_live.py`), not the `gemini-flash-lite-latest` alias, which resolves to `gemini-3.5-flash-lite` and shares its per-model quota |
| Structured output | `with_structured_output(schema, method=…, include_raw=True)`: `json_schema` for google_genai / openai / ollama, `function_calling` for anthropic (`STRUCTURED_METHODS`). Output that does not parse is retried up to `LLM_MAX_RETRIES` times (`LLM_MAX_RETRIES + 1` attempts) |
| Tool calling | `bind_tools` with provider-neutral function schemas (§5) |
| Failure contract | A provider exception or model-construction failure on every model of the chain, or unparseable output, raises `LLMUnavailableError`, which switches the turn to degraded mode (§10) |
| Tests | `tests/unit/test_llm.py::test_build_chat_model_each_provider` builds every provider; `tests/agent/test_llm_gateway.py` covers schema sanitising, name mapping and structured output |

## 10. Degraded / offline mode

| Step | Normal | Degraded replacement |
|---|---|---|
| Safety screen | rules (`safety.assess_input`) | unchanged |
| Router | `router` model + rules backfill | `rules.classify_intent` + `rules.parse_constraints`. Budgets include spoken number words ("under fifteen dollars"); surfaces, eco, brands and exclusions, item form, scent, rating floor, sort, live intent; vague requests → `ambiguous` |
| Clarify question | router model's question | fixed question from `prompts/clarify.md` |
| Planner | function calling | `policy.default_plan`: one `rag.search` (one per compared brand or product for `compare`), plus `web.search` when `web_reason()` requires it. In both modes the plan then goes through `enforce_plan` |
| Retriever / MCP | local | unchanged (rag is fully local; web reports `not_configured` without a key) |
| Answerer + critic | models + rules | `fallback_answer` / `reference_answer` template (grounded by construction), checked by the critic rules |
| TTS | `FallbackTTS[Gemini, say]` | unchanged: Gemini is tried first whenever `TTS_PROVIDER=gemini` and a Google key exist, with `say` as fallback; `TTS_PROVIDER=say` forces offline speech |

| Trigger | Scope |
|---|---|
| `DEGRADED_MODE=1`, or no credentials for `LLM_PROVIDER` (`Settings.has_llm_credentials`; Ollama needs none) | Whole process: the runner builds no gateway |
| Any model call raising `LLMUnavailableError` mid-turn (provider error after LangChain's own retries, `LLM_TIMEOUT_S` timeout, unparseable output) | The rest of that turn (`state["degraded"] = True`); the next turn tries the model again |

The UI shows a "Rule-based mode" badge in the sidebar and "Degraded mode" / "Template answer"
badges per turn. `AgentResult.degraded` and `fallback_used` record the mode. The offline
evaluation runs entirely in this mode ([`EVALUATION.md`](EVALUATION.md) §3.2).

## 11. Voice

| Aspect | Implementation |
|---|---|
| Input | `st.audio_input` recording or WAV/MP3 upload; decoded with PyAV to 16 kHz mono (`voice/audio.py`); other containers (AIFF, FLAC, OGG, WebM) also decode |
| ASR model | faster-whisper, `ASR_MODEL` = `small.en`, `ASR_DEVICE` = `cpu`, `ASR_COMPUTE_TYPE` = `int8`; loaded lazily once and shared across threads |
| Decoding | `language="en"`, `beam_size=5`, `vad_filter=True`, `word_timestamps=False` (segment timestamps), `initial_prompt` = catalog brands and cleaning vocabulary (`DOMAIN_PROMPT`) |
| Silence / bad audio | Peak below 1e-3 (−60 dBFS) skips ASR; undecodable audio yields an empty transcript; neither raises |
| Confidence | duration-weighted means of `avg_logprob` and `no_speech_prob` over segments (the maximum `no_speech_prob` let one pause in a long spoken request void a word-perfect transcript in the ProofAgent voice run). Low confidence (log-prob `< -1.0`, or no-speech `> 0.6` together with log-prob `< -0.5` — Whisper's own rule combines both, and `say` audio scores 0.7–0.9 no-speech on word-perfect transcripts — or empty text; `voice/confidence.is_low_confidence`, importable without faster-whisper) → `clarify`: "Sorry, I didn't catch that clearly. Could you say it again, a little shorter, or type it instead?" |
| Spoken length | ≤ `SPOKEN_MAX_WORDS` (36) words **as spoken** (`text.spoken_word_count`: "$7.25" = 5, "4.6" = 3, a phone number = one per digit), about 13 s with Gemini TTS (measured 0.34–0.38 s per spoken word; limit 15 s). Enforced by the answerer prompt (target `SPOKEN_MAX_WORDS − 8`, because models overshoot), the critic's `spoken_too_long` rule and `fit_spoken` in the templates |
| TTS chain | `TTS_PROVIDER=gemini` with a Google key: `FallbackTTS[GeminiTTS per model of Settings.tts_model_chain() (TTS_MODEL gemini-3.8-flash-lite-tts, then TTS_FALLBACK_MODELS, default gemini-3.1-flash-tts-preview; the free tier allows 10 requests a day per TTS model) over the v1beta API, TTS_VOICE Kore; WAV responses are kept as they are, raw 24 kHz PCM is wrapped in WAV; request timeout TTS_TIMEOUT_S = 10 s), SayTTS (macOS say + afconvert → 16-bit WAV, SAY_VOICE Samantha; only where say exists)]`. Without a key: `say` only. Neither available: speech disabled, answers stay text |
| Output | `audio_out/<run_id>.wav`; `audio_seconds` is measured from the WAV file; the scenario suite's TTS check fails above 15 s |

## 12. Observability

| File | Written by | Content |
|---|---|---|
| `logs/runs/<run_id>.json` | `ShopAgentRunner._write_run_log` | Full `AgentResult`: transcript, intent, constraints, safety, answer, table, citations, offers, evidence, tool calls, trace, critic report, audio, degraded/fallback flags, errors, total ms |
| `logs/prompts.jsonl` | `llm.PromptLogCallback` on every model call | `node`, `model`, `messages` (exact system + user text), `output`, `tool_calls`, `usage`, `latency_ms`, or `error` for failed calls. Only written when a model is in use |
| `logs/tool_calls.jsonl` | `mcp_server/toollog.ToolLogger` on every MCP tool call (server side) | `ts_start`, `ts_end`, `latency_ms`, `tool`, `args`, `status`, `cache_hit`, `result_count`, `sources` (doc_ids or URLs), `error`, plus `provider` (`serper`, `fixture:<name>` or `catalog:<index_version>`, so a fixture run cannot pass for a live one) and `response`, a compact per-hit summary (`doc_id`/`price`/`rating` per catalog hit, `title`/`url`/`price` per web hit, text cut to 80 characters). A failed call has `provider: null` and an empty `response` |

The client builds the same `ToolCallRecord` fields (without `provider` and `response`) for the
UI and the run log. `MCPToolbox.call` / `call_many` never raise: transport and tool errors and a
closed toolbox become `status="error"` records, a call (or a blocked client loop) exceeding
`MCP_TIMEOUT_S` = 35 s (longer than `WEB_TIMEOUT_S` = 25 s, a Gemini-grounded search) a `status="timeout"` record. Only `list_tools` raises
(`ToolUnavailableError`) when discovery fails; `ping()` is a handshake-only liveness check
(≤ 3 s, `PING_TIMEOUT_S`) that never raises.

**Live search providers** (`web_tool.live_search_provider`, `WEB_SEARCH_PROVIDER`):

| Provider | When | How results are built |
|---|---|---|
| Serper | `SERPER_API_KEY` set (`auto` or `serper`) | `/shopping` and `/search` JSON, normalised field by field |
| Gemini Google Search grounding | no Serper key and a Google key (`auto` or `gemini`) | `gemini-3.5-flash` with the `google_search` tool writes `Store \| Title \| Price \| Stock` lines. **Only lines the grounding metadata ties to a source become hits**: the site, link and trust come from that source, and ungrounded lines (an offer from memory) are dropped (`normalize_grounding`). Flash-Lite was tried first and never searched: 0 grounded hits in 8 probes. Flash grounded every probe, in 8–19 s. Requests use a deadline of at least 10 s, the API minimum |
| Fixture | `WEB_SEARCH_FIXTURE` | recorded Serper-shaped JSON (evaluation) |


Example lines from `logs/tool_calls.jsonl` (local offline run; sources and response shortened):

```json
{"ts_start": "2026-11-25T08:58:40.164059+00:00", "ts_end": "2026-11-25T08:58:40.450059+00:00", "latency_ms": 286, "tool": "rag.search", "args": {"query": "eco-friendly stainless-steel cleaner", "filters": {"price_max": 15.0, "eco": ["eco_friendly"], "surface": "stainless_steel"}, "k": 5}, "status": "ok", "cache_hit": null, "result_count": 5, "sources": ["amz23:B00MLIIA1A", "amz23:B0069GMOSA", "…"], "error": null, "provider": "catalog:c846dbd4-20261125T085110Z", "response": [{"doc_id": "amz23:B00MLIIA1A", "price": 7.25, "rating": 4.8}, "…"]}
{"ts_start": "2026-11-25T08:55:49.774470+00:00", "ts_end": "2026-11-25T08:55:49.774470+00:00", "latency_ms": 0, "tool": "web.search", "args": {"query": "Bar Keepers Friend, and is it in stock right now", "mode": "shopping", "num": 5}, "status": "not_configured", "cache_hit": false, "result_count": 0, "sources": [], "error": "Live web search is not configured (SERPER_API_KEY is not set); only catalog data is available.", "provider": "serper", "response": []}
```

**Redaction.** Every JSONL line and run log passes through `logging_utils.redact`, as do LLM and
tool error messages and the conversation history kept in memory (§3.4). It masks:

- Google keys (`AIza…`), `sk-…` keys and hex tokens of 32+ characters;
- e-mail addresses;
- Luhn-valid card numbers;
- phone numbers, except the public Poison Control number.

Details are in [`SAFETY.md`](SAFETY.md) §9.

**In the UI.** The Assistant tab shows the step timeline (one row per `StepLog`), the tool calls
with cache and source information, and the critic issues. The sidebar shows the MCP state and
the discovered tools; "Check again" re-discovers with `list_tools(refresh=True)`, so a server
that went down is reported as unreachable (a failed refresh drops the cached tools). Tools and logs
shows the discovered schemas and the recent `tool_calls.jsonl` lines. Evaluation reads
`eval/results/` (`app/eval_reports.py`).

## 13. Code layout

```
src/shopagent/
├── __main__.py              CLI: `ask` (text/audio, --thread, --json, --no-speak) and `graph --mermaid`
├── config.py                Settings (pydantic-settings, .env, empty values ignored); thresholds, paths, models
├── schemas.py               Pydantic contracts + tool names/bounds (RAG_TOOL, WEB_TOOL, TOOL_NAMES, RAG_MIN_K/RAG_MAX_K,
│                            WEB_MIN_NUM/WEB_MAX_NUM/WEB_DEFAULT_NUM); constraints, payloads, plan, evidence, AgentResult
├── interfaces.py            Protocols: LLMGateway, Toolbox, Retriever, ASREngine, TTSEngine, AgentRunner
├── llm.py                   init_chat_model factory per role + PromptLogCallback (logs/prompts.jsonl)
├── prompts.py               PromptLibrary: loads and renders prompts/*.md ($variables, ## sections)
├── logging_utils.py         redact() for secrets/PII + thread-safe JsonlWriter
├── errors.py                Exception hierarchy (LLMUnavailableError, ToolUnavailableError, …)
├── brands.py                brand_key, BrandVocabulary, FALLBACK_BRANDS, GENERIC_BRAND_KEYS, load_vocabulary (brands.json)
├── number_words.py          Spoken numbers (NUMBER_PHRASE, phrase_value, digitize) for rules, speech and WER
├── timing.py                elapsed_ms() for latency fields
├── mcp_client.py            MCPToolbox: discovery (list_tools(refresh=)), ping(), never-raising calls over HTTP or in-memory
├── agent/
│   ├── graph.py             StateGraph wiring, routing functions, render_mermaid()
│   ├── state.py             AgentState TypedDict, FollowupMode and Node names
│   ├── runner.py            ShopAgentRunner (single entry point), ConversationMemory (redacted), build_runner()
│   ├── deps.py              AgentDeps injected into every node
│   ├── llm_gateway.py       LangChainGateway: route/plan/answer/critique, escaped blocks, schema sanitising, parse_plan
│   ├── policy.py            Tool-use policy: default_plan, enforce_plan, relax, NEVER_RELAXED, should_replan,
│   │                        interleave, reference resolution, matches_filters, ranking
│   ├── rules.py             Rule-based router: constraints parser, intent classifier, LIVE_PATTERN, clears_budget,
│   │                        follow-up cues (refers_to_previous, ordinal_positions, superlative)
│   ├── safety.py            SafetyKB loader, assess_input screen, product_warnings
│   ├── critic_rules.py      Deterministic per-sentence grounding checks
│   ├── reconcile.py         Web ↔ catalog matching, conflicts, effective_price, CITABLE_WEB_RESULTS
│   ├── presentation.py      Comparison table, compared_brands/select_products, citations, evidence_json, escape_markup
│   ├── templates.py         Fallback / reference / unavailable / safety / clarify / scope answers, notices, finalize_answer
│   ├── text.py              Word counts, price formatting, spoken-text fitting
│   ├── trace.py             @traced decorator and StepLog
│   ├── console.py           Plain-text rendering of a turn for the CLI
│   └── nodes/               One module per node: transcribe, router, planner, retriever, reconciler,
│                            answerer, critic, fallback, synthesize, branches (safety/clarify/scope), common
├── mcp_server/
│   ├── server.py            MCPServer with rag.search and web.search (schemas from type hints + models)
│   ├── __main__.py          `python -m shopagent.mcp_server --transport http|stdio`
│   ├── rag_tool.py          RagSearchService + LazyRetriever (load once, retry on failure)
│   ├── web_tool.py          Serper / Gemini-grounding clients, fixtures, normalisation, trust, cache + rate limit
│   ├── cache.py             Thread-safe TTL ResponseCache
│   ├── ratelimit.py         Token bucket with daily cap
│   └── toollog.py           ToolOutcome / audit line writer (logs/tool_calls.jsonl, with provider and response)
├── retrieval/
│   ├── hybrid.py            HybridRetriever: filters, dense + BM25 + RRF, rerank, final score
│   ├── embedder.py          sentence-transformers embedder (lazy, L2-normalised)
│   └── rerank.py            Optional cross-encoder reranker
├── data/
│   ├── preprocess.py        Raw JSONL + CPDat → products.parquet / reviews.parquet
│   ├── enrich.py            Subcategory, eco, surfaces, item form, ingredients, CPDat validation
│   ├── units.py             Size parsing and unit prices
│   └── index.py             Chroma + BM25 index builder and loader, brand vocabulary (brands.json)
├── voice/
│   ├── asr.py               WhisperASR (faster-whisper)
│   ├── confidence.py        is_low_confidence + MIN_AVG_LOGPROB / MAX_NO_SPEECH_PROB
│   ├── tts.py               GeminiTTS, SayTTS, FallbackTTS, build_tts()
│   └── audio.py             PyAV decoding to 16 kHz mono, WAV helpers
├── app/
│   ├── streamlit_app.py     Streamlit entry point, tab wiring and the hero request flow
│   ├── hero.py              Hero component (3D mic, recording, input, picks): data, events, mount
│   ├── cards.py             Escaped HTML cards: answer, sources, steps, table, eval scorecards
│   ├── styles.py            Clay stylesheet, palette (WCAG-checked), static-asset folder
│   ├── static/              Served at app/static/: Outfit font, three.js r170, hero html/css/js
│   ├── components.py        One render function per UI block (escaped output; Brand column hidden)
│   ├── view_models.py       AgentResult → table frame, timeline, citations, badges, tool log
│   ├── eval_reports.py      Readers for eval/results/ (ProofAgent, scenarios, RAG) for the Evaluation tab
│   └── styles.py            Small CSS layer over the Streamlit theme
├── evaluation/
│   ├── scenarios.py         Scenario suite runner and CLI
│   ├── stages.py            Per-stage checks, first-failing-stage attribution
│   ├── rag_eval.py          Constraint P@3, nDCG@5, latency per retriever config
│   ├── reporting.py         JSON + Markdown + PNG report writer
│   ├── voice_cases.py       Synthetic voice inputs (say + noise / speed)
│   └── proofagent_adapter.py  agent(message) -> AgentResponse for ProofAgent
└── resources/
    └── safety_kb.yaml       Hazards with official sources, request screens, response wording
```

The on-screen comparison table has the columns Rank, Product, Price, Live price, $/oz, Rating,
Ingredients / key attributes, Source and Citation. A Brand column exists in the data
(`view_models.TABLE_COLUMNS`), but the UI hides it by default because the product title already
names the brand (`components.TABLE_HIDDEN_COLUMNS`).

## 14. Requirement traceability

| Requirement group | Where implemented | Evidence / tests |
|---|---|---|
| ORCH-01 graph Intent → Plan → Retrieve → Answer/Critic → Voice | `agent/graph.py`, `agent/nodes/*` | §3; `tests/agent/test_graph.py` |
| ORCH-02…04 router: intent, constraints, safety, follow-ups | `nodes/router.py`, `agent/rules.py`, `agent/safety.py`, `brands.py`, `prompts/router.md` | `test_rules.py`, `test_safety.py`, `test_followups.py`, `test_graph.py::test_graph_unsafe_branch` |
| ORCH-05…07 planner: sources, fields, rag-first, web for "current" | `nodes/planner.py`, `agent/policy.py`, `prompts/planner.md` | `test_policy.py` |
| ORCH-08…10 agentic RAG, MCP calls, reconciliation | `nodes/retriever.py`, `nodes/reconciler.py`, `agent/reconcile.py` | `test_graph.py::test_graph_replans_when_insufficient`, `test_followups.py`, `test_reconcile.py` |
| ORCH-11…12 answerer, critic | `nodes/answerer.py`, `nodes/critic.py`, `agent/critic_rules.py`, `agent/templates.py`, `prompts/answerer.md`, `prompts/critic.md` | `test_critic_rules.py`, `test_grounding.py`, `test_templates.py`, `test_graph.py::test_graph_critic_failure_twice_uses_fallback` |
| ORCH-13 logged plans, calls, results, citations | `agent/trace.py`, `logs/runs/`, `logs/tool_calls.jsonl` | §12; `test_runner.py`, `tests/mcp/test_toollog.py` |
| ASR-01…05 | `voice/asr.py`, `voice/audio.py`, `voice/confidence.py`, `nodes/transcribe.py` | §11; `test_graph.py::test_low_confidence_transcript_routes_to_clarify` |
| RAG-01…04, 09 index, embeddings, metadata, hybrid, Chroma | `data/*`, `retrieval/hybrid.py`, `brands.py` | §7–8; `tests/retrieval/test_hybrid.py`, `tests/data/test_brand_vocabulary.py`, `eval/results/rag_eval_offline.md` |
| RAG-05 reranker (optional) | `retrieval/rerank.py` (`USE_RERANKER`) | `rag_eval_offline.md` (hybrid+rerank) |
| RAG-06…08, 10 live data, matching, unit prices, provenance | `mcp_server/web_tool.py`, `agent/reconcile.py`, `data/units.py`, `presentation.py` | §6; `tests/data/test_units.py` |
| MCP-01…14 | `mcp_server/*`, `mcp_client.py` | [`MCP.md`](MCP.md); `tests/mcp/*` |
| TTS-01…03 | `voice/tts.py`, `nodes/synthesize.py`, `templates.fit_spoken` | §11; `test_critic_rules.py::test_critic_spoken_too_long` |
| UI-01…10 | `app/*` | `tests/app/*` |
| EVAL-01…07 | `evaluation/*`, `eval/*` | [`EVALUATION.md`](EVALUATION.md) |
| LLM-01…06 | `config.py`, `llm.py`, `agent/llm_gateway.py`, `presentation.evidence_json` | §9; `tests/unit/test_llm.py`, `tests/agent/test_llm_gateway.py` |
| SAFE-01…06 | `agent/safety.py`, `resources/safety_kb.yaml`, `critic_rules.py`, `web_tool.py`, `logging_utils.py` | [`SAFETY.md`](SAFETY.md) |
| DATA-01…07 | `data/*`, `scripts/fetch_data.sh`, `scripts/match_cpdat_amazon.py` | [`DATA_PLAN.md`](DATA_PLAN.md), notebook |
| PROMPT-01…03 | `prompts/*`, `prompts.py` | [`prompts/README.md`](../prompts/README.md) |

## 15. Where the code differs from the execution plan

[`EXECUTION_PLAN.md`](EXECUTION_PLAN.md) records the design intent. Where the implementation
differs, this document describes the code:

| Topic | Plan | Code |
|---|---|---|
| Node count | "11 nodes" | 12 nodes (the plan's own diagram also has 12) |
| Multi-turn memory | LangGraph `MemorySaver` checkpointer | `ConversationMemory` in `ShopAgentRunner` (no checkpointer) |
| Safety KB location | `agent/safety_kb.yaml` | `resources/safety_kb.yaml` |
| Rule hits | "further classified by the router LLM" | A rule hit short-circuits: no model call, intent `unsafe` |
| Relaxation | eco → rating → subcategory, "up to 2 rounds" | eco → rating_min → subcategory → item_form; the surface, budget and brands are never relaxed; at most 2 retrieval rounds, i.e. one relaxed filter with the defaults |
| Degrade trigger | 2 consecutive failures or an 8 s timeout | The first `LLMUnavailableError` (after the provider's `LLM_MAX_RETRIES` = 1 retry, `LLM_TIMEOUT_S` = 15 s) degrades the rest of the turn; 8 s is the Serper timeout |
| Degraded planner | rag only, web skipped | `default_plan` still adds `web.search` when the request needs live data |
| Chemical warning | a critic rule | Added deterministically in `synthesize` (`product_warnings`) |
| ASR timestamps | word-level | segment-level (`word_timestamps=False`) |
| LLM response cache | SQLite cache in development | not implemented |
| MCP framework | FastMCP | MCP SDK v2 `MCPServer` |
| Scenario suite | ~40 cases | 60 cases (`eval/scenarios/scenarios.yaml`) |
