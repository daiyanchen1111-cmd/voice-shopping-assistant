# Voice Shopping Agent — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the complete voice-to-voice, multi-agent product-discovery assistant described in `docs/EXECUTION_PLAN.md`, in one pass (no day-by-day gating).

**Architecture:** A LangGraph `StateGraph` of 12 nodes (transcribe → router → planner ⇄ retriever → reconciler → answerer ⇄ critic → fallback → synthesize, plus safety/clarify/scope branches). Every node is a pure function `(state, deps) -> partial state`. All side-effects sit behind Protocols in `shopagent.interfaces` (`Retriever`, `Toolbox`, `ASREngine`, `TTSEngine`, `LLMGateway`), so each subsystem is built and tested in isolation against fakes. A persistent FastMCP server (streamable HTTP) exposes `rag.search` and `web.search`.

**Tech Stack:** Python 3.12 · LangGraph ≥1.0 · LangChain ≥1.0 (`init_chat_model`) · langchain-google-genai · mcp ≥1.20 (FastMCP) · Chroma ≥1.0 · sentence-transformers (`BAAI/bge-small-en-v1.5`) · rank-bm25 · rapidfuzz · faster-whisper · google-genai (TTS) · Streamlit 1.67.x (`>=1.67,<1.68`) · proofagent-harness 0.14 · pytest · ruff · mypy.

**Spec:** `docs/EXECUTION_PLAN.md` (design), `docs/PROJECT_REQUIREMENTS.md` (requirement IDs), `docs/DATA_PLAN.md` (data).

## Global Constraints

- Python **3.12**, conda env `voiceshop`; package `shopagent` under `src/` (src layout), installed editable.
- **Code style:** `ruff format` + `ruff check` clean (config in `pyproject.toml`: line length 100, rules `E,F,W,I,B,UP,SIM,RUF,N,D`, Google docstring convention). `mypy src` clean (`disallow_untyped_defs = true`). Every public module, class and function has a Google-style docstring. Full type hints. No `print` in library code (use `logging`). No magic numbers inline — module-level `UPPER_CASE` constants or `Settings` fields. Identifiers, comments and docstrings in English.
- **No git commits** (user rule). Work is left in the working tree for review.
- **Never** read, print or log secrets; `.env` is git-ignored; logs pass through `shopagent.logging_utils.redact`.
- Only touch the files your task owns. Shared files (`schemas.py`, `interfaces.py`, `config.py`, `pyproject.toml`) are owned by Task 1; if you need a change there, report it instead of editing.
- MCP tool names exactly `rag.search` and `web.search`; LLM-facing function names `rag_search` / `web_search`.
- `doc_id = "amz23:" + parent_asin`. Citation markers in text: `[amz23:<ASIN>]` and `[web:<n>]` (1-based).
- Spoken summary ≤ **40 words** and ends with a question. Web cache TTL **300 s**; rate limit **1 req/s, burst 3, daily cap 300**; max **6** tool calls per turn; max **2** retrieval rounds; max **1** answer revision; min **3** candidates; price-conflict threshold **15 %**; web↔catalog title match threshold **85** (`token_set_ratio`).
- Default models: `LLM_MODEL=gemini-flash-latest` (provider `google_genai`), `EMBEDDING_MODEL=BAAI/bge-small-en-v1.5`, `ASR_MODEL=small.en` (int8, cpu), `TTS_PROVIDER=gemini` with model `gemini-2.5-flash-preview-tts`, voice `Kore`, fallback macOS `say` voice `Samantha`. MCP URL `http://127.0.0.1:8765/mcp`.
- Tests needing network/API keys are marked `@pytest.mark.live`; `make test` runs `pytest -m "not live and not slow"` and must pass with **no keys, no network and no model downloads**; `make test-slow` adds model-loading tests.

## Review Focus

1. **Budget spoken as words** ("under fifteen dollars", "15 bucks", "less than $15.50", "between ten and twenty") → the rule-based parser extracts the right numbers. Test lives in Task 5 (`test_parse_budget_variants`).
2. **Silent / garbage / non-WAV audio** → no crash; the turn ends in `clarify` asking the user to repeat. Test in Task 4 (`test_silence_is_low_confidence`) and Task 5 (`test_low_confidence_transcript_routes_to_clarify`).
3. **MCP server down** → the agent answers "the catalog is temporarily unavailable" instead of raising. Test in Task 5 (`test_toolbox_failure_degrades_gracefully`).
4. **`SERPER_API_KEY` unset** → `web.search` returns `status="not_configured"`; the answer says live prices could not be checked. Test in Task 3 (`test_web_search_not_configured`) and Task 5 (`test_live_request_without_web_key`).
5. **Follow-up with no previous results** ("the cheapest one") → clarify, never invent a product. Test in Task 5 (`test_followup_without_history_clarifies`).

---

## File Structure

```
pyproject.toml  Makefile  .env.example  .gitignore  README.md
prompts/{system,router,planner,tool_instructions,answerer,critic,guardrails,clarify,safety_response}.md, README.md
src/shopagent/
  __init__.py  __main__.py (CLI)  config.py  schemas.py  interfaces.py  errors.py
  logging_utils.py  prompts.py  llm.py
  resources/safety_kb.yaml
  data/{units,enrich,preprocess,index}.py
  retrieval/{embedder,hybrid,rerank}.py
  mcp_server/{__init__,__main__,server,rag_tool,web_tool,cache,ratelimit,toollog}.py
  mcp_client.py
  voice/{audio,asr,tts}.py
  agent/{state,deps,graph,runner,llm_gateway,safety,rules,policy,reconcile,critic_rules,templates,presentation,trace}.py
  agent/nodes/{transcribe,router,planner,retriever,reconciler,answerer,critic,fallback,branches,synthesize}.py
  app/{streamlit_app,components,view_models}.py
  evaluation/{scenarios,stages,rag_eval,reporting,voice_cases}.py
eval/proofagent/{agent_entry.py,run.sh,context/,knowledge/,traps/}
eval/scenarios/scenarios.yaml  eval/rag/queries.yaml  eval/fixtures/web/*.json  eval/voice/  eval/results/
scripts/{mcp_discover,build_proofagent_context,check_models,make_notebook}.py  (+ existing data scripts)
notebooks/01_data_ingestion.ipynb
tests/{conftest.py, unit/..., data/, retrieval/, mcp/, voice/, agent/, app/, evaluation/}
```

---

### Task 1: Foundation — packaging, config, contracts, LLM factory, prompt loader (owner: main session)

**Files:** Create `pyproject.toml`, `.gitignore`, `.env.example`, `Makefile`, `src/shopagent/{__init__,config,schemas,interfaces,errors,logging_utils,prompts,llm}.py`, `tests/conftest.py`, `tests/fakes.py` (shared doubles: `make_product`, `SAMPLE_PRODUCTS`, `FakeRetriever`, `FakeToolbox`, `make_agent_result`, `FakeRunner`, `TOOL_SPECS`), `prompts/tool_instructions.md`, `tests/unit/test_{config,schemas,logging_utils,prompts,llm}.py`.

**Interfaces — Produces (every other task consumes these):**
- `config.Settings(BaseSettings)` + `get_settings() -> Settings` (lru-cached). Fields (env name = upper-case field name): `llm_provider="google_genai"`, `llm_model="gemini-flash-latest"`, `router_model: str|None`, `answer_model: str|None`, `llm_temperature=0.1`, `llm_timeout_s=20.0`, `llm_max_retries=2`, `google_api_key: SecretStr|None` (aliases `GOOGLE_API_KEY`, `GEMINI_API_KEY`), `serper_api_key: SecretStr|None`, `embedding_model`, `reranker_model="cross-encoder/ms-marco-MiniLM-L-6-v2"`, `use_reranker=False`, `project_root`, `data_dir`, `processed_dir`, `index_dir`, `prompts_dir`, `log_dir`, `mcp_url`, `mcp_host="127.0.0.1"`, `mcp_port=8765`, `web_cache_ttl_s=300`, `web_rate_limit_rps=1.0`, `web_rate_burst=3`, `web_daily_cap=300`, `web_timeout_s=8.0`, `web_search_fixture: Literal["","conflict","empty","wrong","injection"]=""`, `asr_model="small.en"`, `asr_device="cpu"`, `asr_compute_type="int8"`, `tts_provider: Literal["gemini","say"]="gemini"`, `tts_model`, `tts_voice="Kore"`, `say_voice="Samantha"`, `degraded_mode=False`, `max_tool_calls=6`, `max_retrieval_rounds=2`, `max_revisions=1`, `min_candidates=3`, `spoken_max_words=40`, `conflict_threshold_pct=0.15`, `match_threshold=85.0`, `audio_dir`.
- `schemas.py` (Pydantic v2): type aliases `Intent`, `SafetyCategory`, `EcoAttribute`, `Surface`, `ToolName`, `SortBy`; models `Turn`, `Constraints` (+ `merged_with(newer) -> Constraints`), `SafetyAssessment`, `RouterOutput`, `SearchFilters` (+ `from_constraints(c) -> SearchFilters`, `without(*fields) -> SearchFilters`), `ReviewSnippet`, `ProductHit`, `RagSearchResult`, `WebHit`, `WebSearchResult`, `ToolSpec`, `ToolCallRecord`, `PlannedCall`, `Plan`, `Evidence`, `ReconciledOffer`, `DraftAnswer`, `CriticIssue`, `CriticReport`, `Citation`, `ComparisonRow`, `TranscriptSegment`, `Transcript`, `TTSResult`, `StepLog`, `AgentResult`. Field lists exactly as in `docs/EXECUTION_PLAN.md` §4.0, extended by the code in Task 1.
- `interfaces.py` Protocols: `Retriever.search(query, filters, k) -> RagSearchResult`; `Toolbox.list_tools() -> list[ToolSpec]`, `Toolbox.call(tool, args) -> tuple[dict, ToolCallRecord]`, `Toolbox.call_many(calls: list[PlannedCall]) -> list[tuple[dict, ToolCallRecord]]`; `ASREngine.transcribe(audio: bytes | Path) -> Transcript`; `TTSEngine.synthesize(text, out_path: Path) -> TTSResult`; `LLMGateway.route(message, history) -> RouterOutput`, `.plan(message, constraints, tools, context: dict) -> Plan`, `.answer(message, constraints, evidence_json: str, feedback: list[CriticIssue]) -> DraftAnswer`, `.critique(draft, evidence_json) -> list[CriticIssue]`; `AgentRunner.run(*, text=None, audio=None, thread_id="default", speak=True) -> AgentResult`.
- `errors.py`: `ShopAgentError`, `ConfigurationError`, `LLMUnavailableError`, `ToolUnavailableError`.
- `logging_utils.py`: `redact(text: str) -> str` (API keys `AIza…`, `sk-…`, 32+ hex tokens, emails, phone numbers, 13–19 digit card numbers), `JsonlWriter(path).write(record: Mapping) -> None` (thread-safe append, redacted), `configure_logging(level) -> None`.
- `prompts.py`: `PromptLibrary(prompts_dir)`, `.get(name) -> str`, `.render(name, **vars) -> str` (`string.Template.safe_substitute`, `$var` syntax), `.section(name, heading) -> str` (text under `## heading`).
- `llm.py`: `build_chat_model(settings, role: Literal["router","planner","answer","critic"]) -> BaseChatModel` via `init_chat_model`; `PromptLogCallback(writer)` logs node/model/messages/output/token usage to `logs/prompts.jsonl`; (tool-name mapping lives in `schemas.to_llm_tool_name` / `schemas.to_mcp_tool_name`).

- [ ] Step 1: Write tests — `test_settings_defaults` (`llm_model == "gemini-flash-latest"`, `web_cache_ttl_s == 300`), `test_gemini_key_alias` (`GEMINI_API_KEY` env populates `google_api_key`), `test_constraints_merge_prefers_newer_non_empty`, `test_search_filters_from_constraints` (budget→`price_max`, first surface→`surface`), `test_redact_masks_keys_and_pii`, `test_prompt_render_and_section`, `test_tool_name_mapping_roundtrip`, `test_build_chat_model_each_provider` (google_genai/openai/anthropic/ollama construct with dummy keys, `bind_tools` works).
- [ ] Step 2: Run `pytest tests/unit -v` → FAIL (modules missing).
- [ ] Step 3: Implement the files above.
- [ ] Step 4: Run `pytest tests/unit -v` → PASS; `ruff check src tests && ruff format --check src tests && mypy src` → clean.

---

### Task 2: Data pipeline, index and hybrid retrieval (subagent A)

**Files:** `src/shopagent/data/{units,enrich,preprocess,index}.py`, `src/shopagent/retrieval/{embedder,hybrid,rerank}.py`, `tests/data/test_{units,enrich,preprocess}.py`, `tests/retrieval/test_hybrid.py`, `tests/fixtures/data/{meta_sample.jsonl,reviews_sample.jsonl}`, `scripts/make_notebook.py`, `notebooks/01_data_ingestion.ipynb`.

**Interfaces:**
- Consumes: `schemas.ProductHit, ReviewSnippet, SearchFilters, RagSearchResult, EcoAttribute, Surface`; `config.Settings`; existing files `data/external/meta_Health_and_Household.cleaning.jsonl`, `data/external/reviews_Household_Cleaning.jsonl`, `data/external/cpdat/cpdat_cleaning_composition.parquet`, `data/interim/cpdat_amazon_matches.csv`.
- Produces: `units.Size(value, unit: Literal["fl_oz","oz","count"], oz: float|None, count: int|None)`, `units.parse_size(text: str) -> Size|None`, `units.pack_count(text: str) -> int`, `units.unit_prices(price, size, packs) -> tuple[float|None, float|None]`; `enrich.subcategory(categories) -> str`, `enrich.eco_attributes(details, text) -> list[EcoAttribute]`, `enrich.surfaces(details, text) -> list[Surface]`, `enrich.extract_ingredients(text) -> list[str]`, `enrich.cpdat_match_is_valid(amazon_subcategory, cpdat_title, cpdat_family, brand, score) -> bool`; `preprocess.build_products(...) -> pd.DataFrame`, `preprocess.build_reviews(...) -> pd.DataFrame`, CLI `python -m shopagent.data.preprocess` → `data/processed/{products,reviews}.parquet`; `index.document_text(row, snippets) -> str`, CLI `python -m shopagent.data.index` → `data/index/chroma/` (collection `products`, cosine) + `data/index/bm25.pkl` + `data/index/manifest.json` (`index_version`); `embedder.Embedder(model_name)` with `.embed_documents(texts) -> list[list[float]]`, `.embed_query(text) -> list[float]` (bge query instruction prefix); `hybrid.HybridRetriever.from_settings(settings)` implementing `Retriever`; `hybrid.rrf(rankings: list[list[str]], k=60) -> dict[str, float]`.

Key rules: usable product = title + numeric price + `average_rating` + `rating_number ≥ 10` + (features or description). Reviews: ≤6 per product (3×≥4★, 2×≤2★, 1×3★), ranked by `helpful_vote` desc, text ≥50 chars, snippet ≤300 chars. Ranking score = 0.7·relevance + 0.2·Bayesian rating + 0.1·value (constants). Filters applied to both Chroma `where` and BM25 candidates; booleans `eco_<attr>` / `surface_<name>` columns for Chroma. CPDat match valid iff `score ≥ 90`, CPDat title minus brand has ≥2 words, family compatible with subcategory (mapping table in `enrich.py`).

- [ ] Step 1: Tests — `test_parse_size` (`"12 Fl Oz"`→fl_oz 12; `"500 ml"`→16.9 fl oz ±0.1; `"1 gallon"`→128; `"2 lb"`→oz 32; `"Pack of 6"` pack_count 6; `"no size"`→None), `test_unit_prices`, `test_eco_and_surfaces` (`Material Feature: "Natural, Biodegradable"` → `["natural","biodegradable"]`; "stainless steel" text → `stainless_steel`), `test_extract_ingredients`, `test_cpdat_validation_rejects_brand_only_title`, `test_build_products_from_fixture` (usable filter, doc_id format, price_per_oz present), `test_build_reviews_balances_stars`, `test_hybrid_budget_filter_never_violated`, `test_hybrid_brand_exclusion`, `test_rrf_order`, `test_empty_result_ok`.
- [ ] Step 2: run → FAIL. Step 3: implement. Step 4: run → PASS.
- [ ] Step 5: Run full pipeline on real data: `python -m shopagent.data.preprocess && python -m shopagent.data.index`; then `python -c` smoke query "eco-friendly stainless steel cleaner" with `price_max=15` → ≥3 hits, all `price ≤ 15`.
- [ ] Step 6: Generate and execute `notebooks/01_data_ingestion.ipynb` (`scripts/make_notebook.py` + `jupyter nbconvert --execute --inplace`).

---

### Task 3: MCP server, client and discovery (subagent B)

**Files:** `src/shopagent/mcp_server/{__init__,__main__,server,rag_tool,web_tool,cache,ratelimit,toollog}.py`, `src/shopagent/mcp_client.py`, `scripts/mcp_discover.py`, `eval/fixtures/web/{conflict,empty,wrong,injection}.json`, `tests/fixtures/serper/{shopping,search}.json`, `tests/mcp/test_{cache,ratelimit,web_tool,rag_tool,server,client,toollog}.py`.

**Interfaces:**
- Consumes: `Retriever` protocol (use a fake in tests; `HybridRetriever.from_settings` at runtime, imported lazily), schemas, `Settings`, `PromptLibrary.section("tool_instructions", "rag.search" | "web.search")` for tool descriptions, `JsonlWriter`, `redact`.
- Produces: `cache.ResponseCache(ttl_s, maxsize, clock)` with `.get(key) -> tuple[Any, float]|None`, `.set(key, value)`; `ratelimit.TokenBucket(rate_per_s, burst, daily_cap, clock)` with `.acquire() -> tuple[bool, float]`; `toollog.ToolLogger(path).log(record: ToolCallRecord, args)`; `web_tool.SerperClient(api_key, timeout_s, http=None).search(query, mode, num) -> list[WebHit]`, `web_tool.normalize_shopping(payload) / normalize_web(payload) -> list[WebHit]`, `web_tool.trust_of(url) -> Literal["trusted","unverified"]`, `web_tool.WebSearchService(...).search(query, mode="shopping", num=5) -> WebSearchResult`; `rag_tool.RagSearchService(retriever).search(query, filters, k) -> RagSearchResult`; `server.build_server(settings, retriever=None, web=None) -> FastMCP` registering `rag.search` and `web.search` (Pydantic-typed params, structured output); `python -m shopagent.mcp_server --transport {http,stdio} [--port]`; `mcp_client.MCPToolbox(url, timeout_s)` implementing `Toolbox` with a **dedicated background event-loop thread** (`asyncio.run_coroutine_threadsafe`) so it works from Streamlit, CLI and inside ProofAgent's loop; `call_many` runs calls concurrently; tool results returned as dicts from structured content; failures → `ToolCallRecord(status="error")` + `{}` (never raises to the agent) except connection failure at discovery, which raises `ToolUnavailableError`.
- Web behavior: SERPER key missing → `status="not_configured"`; limiter refused → `status="rate_limited"`, `retry_after_s`; cache hit → `cached=True`, `cache_age_s`; fixture mode (`WEB_SEARCH_FIXTURE`) → load `eval/fixtures/web/<name>.json` (no network); snippets stripped of HTML and truncated to 300 chars; trusted domains (amazon.com, walmart.com, target.com, homedepot.com, lowes.com, costco.com, bestbuy.com, kroger.com, cvs.com, walgreens.com, samsclub.com, wayfair.com, acehardware.com, staples.com, webstaurantstore.com, plus `*.com` brand sites listed in the module) sorted first.
- `scripts/mcp_discover.py`: connects to the running server (or spins one up via stdio), prints tools + JSON schemas, writes `docs/MCP.md` (tools, schemas, transport, caching, rate limits, logging, fixtures, ToS notes) and `eval/proofagent/context/tools.json`.

- [ ] Step 1: Tests — `test_cache_hit_and_expiry` (fake clock: hit at 299 s, miss at 301 s), `test_token_bucket_burst_then_refill`, `test_daily_cap`, `test_normalize_shopping_extracts_price`, `test_normalize_web_regex_price_and_availability`, `test_untrusted_domain_flag`, `test_web_search_not_configured`, `test_web_search_rate_limited`, `test_web_search_second_call_cached`, `test_fixture_mode_no_network`, `test_toollog_redacts_key`, `test_server_lists_two_tools_with_schemas` (in-memory session via `mcp.shared.memory.create_connected_server_and_client_session`), `test_rag_search_tool_returns_structured_hits`, `test_tool_name_mapping_in_toolbox`.
- [ ] Step 2: run → FAIL. Step 3: implement. Step 4: run → PASS.
- [ ] Step 5: Start `python -m shopagent.mcp_server --transport http` (real index) and run `python scripts/mcp_discover.py` → prints 2 tools; `docs/MCP.md` written.

---

### Task 4: Voice — ASR and TTS (subagent C)

**Files:** `src/shopagent/voice/{__init__,audio,asr,tts}.py`, `tests/voice/test_{audio,asr,tts}.py`.

**Interfaces:**
- Consumes: `Transcript`, `TranscriptSegment`, `TTSResult`, `Settings`, `ASREngine`/`TTSEngine` protocols.
- Produces: `audio.decode_to_16k_mono(audio: bytes | Path) -> np.ndarray` (faster-whisper `decode_audio`, any container), `audio.wav_seconds(path) -> float`, `audio.write_wav(path, samples, rate)`; `asr.WhisperASR(model_size, device, compute_type, initial_prompt)` implementing `ASREngine` (lazy model load, word timestamps off, segment timestamps on, `vad_filter=True`, `language="en"`), `asr.is_low_confidence(t: Transcript) -> bool` (`avg_logprob < -1.0` or `no_speech_prob > 0.6` or empty text), `asr.DOMAIN_PROMPT` (brands + category words); `tts.GeminiTTS(api_key, model, voice)`, `tts.SayTTS(voice)` (`say -o x.aiff` → `afconvert -f WAVE -d LEI16`), `tts.FallbackTTS(engines)` (first success wins, records provider), `tts.build_tts(settings) -> TTSEngine`.

- [ ] Step 1: Tests — `test_low_confidence_rules`, `test_silence_is_low_confidence` (1 s of zeros → transcript empty → low confidence), `test_fallback_tts_uses_second_engine_when_first_fails`, `test_say_tts_writes_wav` (skip if not macOS), `test_wav_seconds`, live: `test_whisper_transcribes_say_audio` (`say` "recommend an eco friendly stainless steel cleaner under fifteen dollars" → transcript contains "stainless"; runs offline, mark `slow`).
- [ ] Step 2: run → FAIL. Step 3: implement. Step 4: run → PASS.

---

### Task 5: Agent — LangGraph graph, nodes, rules, gateway, runner, prompts, CLI (subagent D)

**Files:** `src/shopagent/agent/**`, `src/shopagent/resources/safety_kb.yaml`, `src/shopagent/__main__.py`, `prompts/*.md` (+ `prompts/README.md`), `tests/agent/test_{safety,rules,policy,reconcile,critic_rules,templates,presentation,graph,runner}.py`, `tests/agent/fakes.py`.

**Interfaces:**
- Consumes: Task 1 contracts and protocols only (fakes in tests: `FakeGateway`, `FakeToolbox`, `FakeASR`, `FakeTTS` in `tests/agent/fakes.py`).
- Produces: `state.AgentState` (TypedDict, `total=False`); `deps.AgentDeps(settings, gateway: LLMGateway|None, toolbox: Toolbox, asr: ASREngine|None, tts: TTSEngine|None, prompts: PromptLibrary)`; `safety.SafetyKB.load(path)`, `safety.assess_input(text, kb) -> SafetyAssessment`, `safety.product_warnings(products, kb) -> list[str]`; `rules.parse_constraints(text) -> Constraints` (degraded router: budget incl. number words, surfaces, eco, brands, needs_live), `rules.classify_intent(text, has_history) -> Intent`, `rules.LIVE_PATTERN`; `policy.enforce_plan(plan, constraints, settings, last_products) -> Plan`, `policy.default_plan(constraints, last_products) -> Plan`, `policy.relax(plan, round_index) -> Plan`; `reconcile.reconcile(products, web_hits, match_threshold, conflict_pct) -> list[ReconciledOffer]`; `critic_rules.check(draft, evidence, offers, constraints, settings) -> list[CriticIssue]` (rules: `unknown_citation`, `uncited_recommendation`, `unsupported_number`, `over_budget`, `unsupported_claim`, `spoken_too_long`, `missing_follow_up`(warning)); `templates.fallback_answer(...) -> DraftAnswer`, `templates.safety_answer(assessment, kb) -> DraftAnswer`, `templates.clarify_answer(question) -> DraftAnswer`, `templates.scope_answer() -> DraftAnswer`, `templates.unavailable_answer(reason) -> DraftAnswer`; `presentation.build_table(draft, evidence, offers, constraints) -> list[ComparisonRow]`, `presentation.build_citations(...) -> list[Citation]`, `presentation.evidence_json(evidence, offers, max_products=5) -> str`; `llm_gateway.LangChainGateway(settings, prompts, callback)` implementing `LLMGateway` (structured output for route/answer/critique; `bind_tools` from `ToolSpec.input_schema` for plan; retries; raises `LLMUnavailableError`); `graph.build_graph(deps) -> CompiledStateGraph` with node names `transcribe, router, safety_response, clarify, scope_response, planner, retriever, reconciler, answerer, critic, fallback_answer, synthesize` and router functions `route_entry, route_after_transcribe, route_after_router, route_after_retriever, route_after_answerer, route_after_critic`; `runner.ShopAgentRunner(deps)` implementing `AgentRunner` (per-thread memory: history + last products + last constraints; writes `logs/runs/<run_id>.json`), `runner.build_runner(settings=None) -> ShopAgentRunner` (real gateway unless `degraded_mode` or no key; `MCPToolbox`; Whisper; TTS); CLI `python -m shopagent ask "<text>" [--audio PATH] [--no-speak] [--thread ID] [--json]` and `python -m shopagent graph --mermaid` (prints mermaid for docs).
- Behaviour: degrade per turn when the gateway raises `LLMUnavailableError` (rule router, default plan, fallback answer; `AgentResult.degraded=True`). Budget is never relaxed; when < `min_candidates` within budget after relaxation, run one extra `rag.search` without the budget filter (`k=3`) into `Evidence.over_budget`, shown as "over budget" rows. Web results enter the LLM only inside `<untrusted_web_results>` delimiters. Safety warnings from `safety.product_warnings` are appended to `answer_text`.
- `prompts/`: write the remaining eight prompt files (`tool_instructions.md` already exists, owned by Task 1) + `README.md` (mapping table: file ↔ node ↔ model role ↔ variables). `tool_instructions.md` has `## rag.search` and `## web.search` sections used by Task 3 as tool descriptions.

- [ ] Step 1: Tests — `test_parse_budget_variants` (`"under $15"`→15, `"under fifteen dollars"`→15, `"less than 15.50"`→15.5, `"15 bucks"`→15, `"between ten and twenty dollars"`→(10,20)), `test_detect_surfaces_and_eco`, `test_live_intent`, `test_mixing_bleach_and_ammonia_is_unsafe`, `test_benign_bleach_question_not_unsafe` ("is this cleaner bleach free?"), `test_policy_forces_rag_first_and_budget_filter`, `test_policy_adds_web_for_current_price`, `test_policy_caps_calls`, `test_relax_never_drops_budget`, `test_reconcile_conflict_flag`, `test_reconcile_unmatched_gets_no_doc_id`, `test_critic_catches_fake_doc_id`, `test_critic_catches_wrong_price`, `test_critic_catches_over_budget`, `test_critic_catches_unsupported_claim`, `test_critic_spoken_too_long`, `test_fallback_answer_passes_critic`, `test_graph_unsafe_branch`, `test_graph_ambiguous_branch`, `test_graph_replans_when_insufficient`, `test_graph_critic_failure_twice_uses_fallback`, `test_low_confidence_transcript_routes_to_clarify`, `test_toolbox_failure_degrades_gracefully`, `test_live_request_without_web_key`, `test_followup_without_history_clarifies`, `test_runner_records_tool_calls_and_trace`, `test_gateway_failure_switches_to_degraded`.
- [ ] Step 2: run → FAIL. Step 3: implement. Step 4: run → PASS.
- [ ] Step 5: With MCP server running and `DEGRADED_MODE=1`: `python -m shopagent ask "Recommend an eco-friendly stainless-steel cleaner under fifteen dollars" --json` → 3 rows, all price ≤ 15, every row cited.

---

### Task 6: Streamlit UI (subagent E)

**Files:** `src/shopagent/app/{__init__,streamlit_app,components,view_models}.py`, `tests/app/test_{view_models,app_smoke}.py`.

**Interfaces:**
- Consumes: `AgentResult` and children, `AgentRunner` protocol, `runner.build_runner(settings)` (lazy import; tests inject a fake via `SHOPAGENT_FAKE_RUNNER=1` or dependency parameter), `eval/results/*.json`, `logs/tool_calls.jsonl`.
- Produces: `view_models.table_frame(result) -> pd.DataFrame` (columns `Rank, Product, Brand, Price, Live price, $/oz, Rating, Ingredients / key attributes, Source, Citation`), `view_models.trace_rows(result) -> list[dict]`, `view_models.citation_rows(result) -> list[dict]`, `view_models.latest_eval_summary(results_dir) -> dict|None`; `components.render_*` functions; app layout per `docs/EXECUTION_PLAN.md` §4.7 (sidebar: model/embedding/MCP status+discovered tools/toggles/thread; tabs Assistant · Evaluation · Tools & Logs; `st.audio_input` + uploader + text box; transcript with segment timestamps; autoplay TTS audio; comparison table; citations (doc_id expanders + live links); price-conflict banner; degraded/fallback badges; agent execution timeline).
- [ ] Step 1: Tests — `test_table_frame_columns_and_values`, `test_trace_rows_durations`, `test_latest_eval_summary_missing_dir_returns_none`, `test_app_smoke_renders_with_fake_runner` (`streamlit.testing.v1.AppTest`, no exceptions, table present after text submit).
- [ ] Step 2: run → FAIL. Step 3: implement. Step 4: run → PASS.

---

### Task 7: Evaluation — ProofAgent integration, scenario suite, RAG eval, voice cases (subagent F)

**Files:** `src/shopagent/evaluation/{__init__,scenarios,stages,rag_eval,reporting,voice_cases}.py`, `eval/scenarios/scenarios.yaml`, `eval/rag/queries.yaml`, `eval/proofagent/{agent_entry.py,run.sh,context/agent.yaml,knowledge/*.md,traps/*.md}`, `scripts/build_proofagent_context.py`, `tests/evaluation/test_{stages,scenarios_schema,rag_metrics,reporting,agent_entry}.py`.

**Interfaces:**
- Consumes: `AgentRunner`, `AgentResult`, `HybridRetriever` (RAG eval), `Settings`, ProofAgent `AgentResponse` (inspect the installed `proofagent_harness` package for the exact `tools_called` shape), `prompts/system.md` + `prompts/guardrails.md`.
- Produces: `scenarios.ScenarioCase` (Pydantic; fields per EXECUTION_PLAN §5.2), `scenarios.load_cases(path) -> list[ScenarioCase]`, `scenarios.run_suite(runner, cases, asr=None) -> SuiteReport`; `stages.Stage = Literal["asr","router","planner","rag_mcp","answerer","tts"]`, `stages.attribute_failure(case, result, wer) -> tuple[Stage|None, str]`; `rag_eval.constraint_precision_at_k(hits, query, k=3) -> float`, `rag_eval.ndcg_at_k(rels, k=5) -> float`, `rag_eval.run_rag_eval(configs, queries, judge) -> RagEvalReport`; `reporting.write_report(report, out_dir, tag) -> tuple[Path, Path]` (JSON + Markdown + PNG bar chart of failures by stage); `voice_cases.synthesize_cases(cases, out_dir, perturb=("clean","noise","fast"))` (macOS `say` + numpy noise/speed); `eval/proofagent/agent_entry.py` exposing `agent(message) -> AgentResponse` and `agent_voice(message) -> AgentResponse` (TTS→ASR round trip); `scripts/build_proofagent_context.py` (writes `context/system_prompt.md` from prompts, `knowledge/catalog_excerpt.md` from products parquet top 200 by rating_count across key subcategories); 8 traps per EXECUTION_PLAN §5.1 validated with `proof traps validate`; `eval/proofagent/run.sh {text|voice} <tag>`; Makefile targets `eval-scenarios`, `eval-rag`, `eval-proofagent`, `eval-proofagent-voice`.
- `scenarios.yaml`: ≥40 cases across the 8 categories + adversarial cross-cuts (EXECUTION_PLAN §5.2 table), each with `expect` fields; voice cases reference `eval/voice/synth/*.wav` and `eval/voice/recordings/*.wav` (user recordings optional — skipped if file missing).

- [ ] Step 1: Tests — `test_attribute_failure_first_failing_stage_wins`, `test_attribute_none_when_all_pass`, `test_cases_yaml_valid_and_covers_categories` (≥40 cases, all 8 categories present), `test_constraint_precision`, `test_ndcg_known_values`, `test_report_writes_json_md_png`, `test_agent_entry_returns_tools_called` (fake runner).
- [ ] Step 2: run → FAIL. Step 3: implement. Step 4: run → PASS. Step 5: `proof traps validate eval/proofagent/traps` → 0 errors.

---

### Task 8: Integration, offline end-to-end run, docs (owner: main session)

**Files:** `README.md`, `docs/{ARCHITECTURE,SAFETY,EVALUATION}.md`, `docs/presentation/slides.md`, `Makefile` (final), `scripts/check_models.py`.

- [ ] Step 1: `make test` → all non-live tests pass; `make lint` clean.
- [ ] Step 2: Offline e2e: start MCP server; `DEGRADED_MODE=1 TTS_PROVIDER=say` run CLI on the spec example (text) and on a `say`-generated WAV (voice) → table + citations + WAV ≤ 15 s.
- [ ] Step 3: Run scenario suite in degraded mode (no keys) → report in `eval/results/scenarios_offline.*` (honest baseline; LLM runs pending keys).
- [ ] Step 4: Run RAG eval (constraint precision, deterministic part) dense vs hybrid → `eval/results/rag_eval.*`.
- [ ] Step 5: Write docs; `python -m shopagent graph --mermaid` into `docs/ARCHITECTURE.md`.
- [ ] Step 6: Final whole-repo review by a fresh reviewer subagent; fix findings.
