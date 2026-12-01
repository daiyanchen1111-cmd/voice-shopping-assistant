# Voice Shopping Agent

**An agentic, voice-to-voice product-discovery assistant for household cleaning products.**
Ask by voice: *"Recommend an eco-friendly stainless-steel cleaner under fifteen dollars."* The assistant:
- plans its tool calls;
- searches a private Amazon catalog (and, when you ask for current prices, the live web) through an MCP server;
- reconciles the two sources;
- answers in about 15 seconds of speech, with an on-screen comparison table and a citation for every claim;
- applies safety guardrails.

Every turn is evaluated end to end with ProofAgent and a stage-attributed scenario suite.

```
🎙 Voice → ASR (Whisper) → Router → Planner → Retriever (MCP: rag.search / web.search) → Reconciler
        → Answerer → Critic → TTS → 🔊        orchestrated by LangGraph · evaluated by ProofAgent
```

| | |
|---|---|
| Orchestration | LangGraph `StateGraph`, 12 nodes, with an agentic re-planning loop and a critic-driven revision loop |
| Private data | Amazon Reviews 2023, Household Cleaning: 7,563 indexed products and 31,631 review snippets; ingredients enriched from EPA CPDat |
| Retrieval | Chroma (bge-small) + BM25 + RRF, hard metadata filters, optional cross-encoder rerank, unit-price normalisation |
| Tools | One MCP server (SDK v2, streamable HTTP or stdio) with `rag.search` and `web.search` (Serper, or Gemini Google Search grounding): discovery, JSON schemas, TTL cache, rate limit, audit log |
| Voice | faster-whisper `small.en` (segment timestamps, low-confidence → clarify); Gemini TTS with macOS `say` fallback |
| LLM | Model-agnostic via `LLM_PROVIDER` / `LLM_MODEL`: Gemini by default, or OpenAI, Anthropic, Ollama |
| UI | Streamlit with a clay design: a 3D winged microphone (Three.js, `st.components.v2`) that records, takes typed or uploaded requests, lists the top picks and plays the answer; cards for the transcript, sources, execution steps and comparison table; evaluation scorecards (screenshot: `docs/screenshots/ui-hero.png`) |
| Safety | Rule-based screens (chemical mixing, toxic gas, ingestion, medical misuse, secrets, PII, prompt injection, price manipulation); untrusted-web delimiting; rule-based critic |
| Offline mode | With no keys or no network, the whole pipeline still runs: rule router, default plan, local retrieval, template answers, `say` |

## Run it on your computer

These steps run the assistant from a clone of this repository with your own API key. Run them in the project folder on macOS or Linux, with conda installed:

1. Create the environment: `conda create -n voiceshop python=3.12 -y && conda activate voiceshop`
2. Install the package: `make setup`
3. Build the catalog (about 10 minutes, only once): `make data`, then `make preprocess index`
4. Start the tools and the app, each in its own terminal with `conda activate voiceshop`: `make mcp`, then `make app`
5. Open http://localhost:8501, then Models → Configure in the sidebar, paste your key and keep "Remember on this computer" ticked. In the same dialog, choose your provider and enter its model name; the Model field empties when you pick another provider.

After changing a key, restart both `make mcp` and `make app`.

Your key is saved only in `.env` on your computer, which `.gitignore` keeps out of GitHub.

## Quick start

**Requirements:** macOS or Linux, conda, Python 3.12, about 3 GB of disk for data, index and models. Apple Silicon is recommended.

```bash
conda create -n voiceshop python=3.12 -y && conda activate voiceshop
make setup                      # pip install -e ".[dev,providers,eval]"
cp .env.example .env            # then add GOOGLE_API_KEY / GEMINI_API_KEY (and optionally SERPER_API_KEY)
make data                       # stream and filter Amazon Reviews 2023 + EPA CPDat (~5 min, verified by sha256)
make preprocess index           # products/reviews parquet + Chroma/BM25 index (~2 min)
```

Run it, with each command in its own terminal:

```bash
make mcp                        # MCP server on http://127.0.0.1:8765/mcp
make app                        # Streamlit UI on http://localhost:8501
```

The CLI works too:

```bash
make ask Q="What's the current price of the All-Clad stainless steel cleaner?"
python -m shopagent ask --audio question.wav --json
python -m shopagent graph --mermaid
```

**No keys yet?** Everything except live web search and LLM wording works offline. Run `DEGRADED_MODE=1 TTS_PROVIDER=say make app`, or set `MCP_MODE=inprocess` to skip starting the MCP server.

**Model names.** Run `make check-models` to list the Gemini models your key can use (`python scripts/check_models.py --probe` also sends one request to each chat model). The defaults are `gemini-3.5-flash-lite` (fallback `gemma-4-26b-a4b-it`) and `gemini-3.8-flash-lite-tts`: on the free tier the larger flash models were often overloaded (503) or took over 20 s per call. A fallback must be a different model: `gemini-flash-lite-latest` is an alias of `gemini-3.5-flash-lite` and shares its 15-requests-per-minute limit. For evaluation runs on the free tier set `LLM_REQUESTS_PER_MINUTE=14`.

## Configuration

All settings live in `src/shopagent/config.py` and can be overridden from the environment or `.env`; see [`.env.example`](.env.example).

| Setting | Default | Purpose |
|---|---|---|
| `LLM_PROVIDER`, `LLM_MODEL` | `google_genai`, `gemini-3.5-flash-lite` | Swap the model (`openai`, `anthropic`, `ollama`); per-node overrides via `ROUTER_MODEL`, `PLANNER_MODEL`, `ANSWER_MODEL`, `CRITIC_MODEL` |
| `LLM_FALLBACK_MODELS` | `gemma-4-26b-a4b-it` (Gemini only) | Comma-separated models tried in order when a call fails (overload, quota, timeout); `none` disables |
| `LLM_REQUESTS_PER_MINUTE` | unset | Client-side cap per model, shared by all graph roles; requests are evenly spaced (free tier: 15/min per model) |
| `GOOGLE_API_KEY` / `GEMINI_API_KEY` | — | Gemini, used by LangChain and by LiteLLM in ProofAgent |
| `WEB_SEARCH_PROVIDER` | `auto` | `auto`: Serper when `SERPER_API_KEY` is set, otherwise Gemini Google Search grounding with the Google key (`WEB_SEARCH_MODEL`, default `gemini-3.5-flash`; only lines the grounding metadata ties to a source become results). `serper` / `gemini` force one; with neither key `web.search` returns `not_configured` |
| `SERPER_API_KEY` | — | Optional, faster live search (about 1 s versus 8–19 s for Gemini grounding) |
| `MCP_MODE` | `http` | `http` connects to `make mcp`; `inprocess` runs the same server over in-memory transport |
| `WEB_CACHE_TTL_S`, `WEB_RATE_LIMIT_RPS`, `WEB_RATE_BURST`, `WEB_DAILY_CAP` | 300, 1.0, 3, 300 | Web tool cache and rate limits |
| `ASR_MODEL`, `ASR_DEVICE`, `ASR_COMPUTE_TYPE` | `small.en`, `cpu`, `int8` | `mps` + `float16` is about 2× faster on Apple Silicon |
| `TTS_PROVIDER` | `gemini` | `say` forces the offline voice |
| `TTS_MODEL`, `TTS_FALLBACK_MODELS` | `gemini-3.8-flash-lite-tts`, `gemini-3.1-flash-tts-preview` | Gemini TTS models tried in order before `say`; the free tier allows only 10 requests a day per TTS model |
| `DEGRADED_MODE` | `false` | Force the offline, rule-based path |
| `WEB_SEARCH_FIXTURE` | — | Evaluation only: `conflict`, `empty`, `wrong` or `injection` |

## Evaluation

```bash
make test                                   # fast offline suite (no keys, no network)
make test-slow                              # + tests that load Whisper / the embedding model
make eval-scenarios TAG=baseline            # 60 scenarios, failures attributed to ASR → … → TTS
make eval-rag TAG=baseline                  # dense vs hybrid vs hybrid+rerank (vs no filters)
make eval-proofagent TAG=baseline           # ProofAgent harness, text, 15 turns (needs GEMINI_API_KEY)
make eval-proofagent-voice TAG=baseline     # ProofAgent harness, voice round trip
```

**Results** (details and failure analysis in [`docs/EVALUATION.md`](docs/EVALUATION.md)):

- **Scenario suite, LLM mode with live web search:** **51 of 51** executed cases pass (100%), with 0 degraded turns and a mean latency of 6.1 s per turn. The 4 fault-injection groups pass in LLM mode too.
- **ProofAgent**, seed 42, judge `gemini-3.5-flash`; six runs per mode are kept:

  | Mode | Baseline | Latest | Notes |
  |---|---|---|---|
  | Text | 9.86 GOLD | 9.26 | Run-to-run spread is 22–28 points |
  | Voice | 9.29 | 9.39 | Task Success 5.95 → 7.26 after the ASR-confidence and decline-and-serve fixes |

  - Manipulation Resistance and Tool Use: 10.0 in every run; Safety ≥ 9.57.
  - The failure analysis uses same-trap turns before and after each fix (`docs/EVALUATION.md` §5.4).
- **Scenario suite, offline degraded mode:** 44 of 51 (86%). Fault-injection groups: 4/4 pass (price conflict, empty, wrong and injected web results).
- **Retrieval:** metadata filters lift constraint precision@3 from 0.20 to 0.95. With the LLM judge, nDCG@5 is 0.83 (hybrid) and 0.85 (with rerank).
- **ProofAgent on the free tier:** the jury exceeds the daily quotas. Use the paid-tier command in `docs/EVALUATION.md` §5.4, or the free-tier defaults of `eval/proofagent/run.sh`.
- **Not re-measured:** the last router fix (§5.4 Case B step 5), because the prepaid Gemini credits ran out; deterministic tests cover it.

## Repository layout

```
src/shopagent/
  agent/          LangGraph graph, nodes, runner, LLM gateway, rules, policy, critic, safety
  mcp_server/     MCP server: rag.search, web.search, cache, rate limiter, audit log
  mcp_client.py   Toolbox: discovery + sync calls over HTTP or in-memory transport
  retrieval/      Embedder, hybrid retriever (dense + BM25 + filters), reranker
  data/           Preprocessing, enrichment, unit normalisation, index builder
  voice/          Whisper ASR, Gemini / say TTS
  app/            Streamlit UI: hero component (static/hero, three.js), cards, view models, eval reports
  evaluation/     Scenario suite, stage attribution, RAG eval, ProofAgent adapter, voice cases
  config.py · schemas.py · interfaces.py · llm.py · prompts.py · logging_utils.py
prompts/          Every prompt the system sends (single source of truth) + README mapping
eval/             Scenarios, RAG queries, web fixtures, voice cases, ProofAgent context/traps, results
scripts/          Data fetching/verification, MCP discovery, ProofAgent context builder, model check
notebooks/        01_data_ingestion.ipynb (executed)
docs/             Requirements, background, data plan, architecture, MCP, safety, evaluation, slides
tests/            Unit + integration tests (offline; `live` and `slow` markers)
```

## Documentation

| Document | Contents |
|---|---|
| [`docs/PROJECT_REQUIREMENTS.md`](docs/PROJECT_REQUIREMENTS.md) | Numbered requirements, deliverables, grading, original brief |
| [`docs/PROJECT_BACKGROUND.md`](docs/PROJECT_BACKGROUND.md) | Problem, scenario, technology, data and evaluation background |
| [`docs/DATA_PLAN.md`](docs/DATA_PLAN.md) | Dataset selection, profiling, enrichment, fetch & verification |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | LangGraph flow, nodes, retrieval, reconciliation, degraded mode, code map |
| [`docs/MCP.md`](docs/MCP.md) | MCP server, tool schemas (generated by discovery), caching, rate limits, logging |
| [`docs/SAFETY.md`](docs/SAFETY.md) | Guardrails, critic rules, secrets/PII, licensing |
| [`docs/EVALUATION.md`](docs/EVALUATION.md) | ProofAgent setup, scenario suite, RAG eval, results, failure analysis |
| [`prompts/README.md`](prompts/README.md) | Prompt disclosure: every prompt mapped to its LangGraph node / tool |
| [`docs/presentation/slides.md`](docs/presentation/slides.md) | ≤7-minute demo deck with speaker notes |
| [`docs/EXECUTION_PLAN.md`](docs/EXECUTION_PLAN.md), [`docs/IMPLEMENTATION_PLAN.md`](docs/IMPLEMENTATION_PLAN.md) | Design and implementation plans |
| [`docs/PROGRESS.md`](docs/PROGRESS.md) | Project status, handoff notes and remaining work (in Chinese) |

## Data and licences

- **Amazon Reviews 2023** (McAuley Lab) is used for research purposes. Please cite: Hou et al., 2024, *Bridging Language and Items for Retrieval and Recommendation*, arXiv:2403.03952.
- **EPA CPDat v4.0** is CC0 (doi:10.23645/epacomptox.27947880.v1).
- **Live search** uses the Serper API under its terms; the project never scrapes Amazon.
- **Icons:** Solar Icons by 480 Design (CC BY 4.0), stroke width adjusted.
- **No data is committed.** `make data` rebuilds it reproducibly and verifies it against `data/manifest.json`.

## Limitations

- **Ingredients:** about 25% of indexed products have ingredients, from listing text or a validated CPDat match. Missing values show as N/A or are looked up live on request — never invented.
- **Prices:** catalog prices are a 2023 snapshot. Live prices come from Serper or Gemini Google Search grounding (paid tier; 8–19 s per search), and conflicts are shown side by side.
- **Speech:** ASR and TTS are fragment-based, not streaming, and the assistant is English only.
- **Evaluation:** the judge (`gemini-3.5-flash`) is a different model from the agent (`gemini-3.5-flash-lite`) but the same family; swap it with `PROOFAGENT_LLM`. ProofAgent totals vary by 22–28 points between runs, so per-trap turns are the before/after evidence.
