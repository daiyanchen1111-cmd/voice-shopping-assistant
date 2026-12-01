# Voice Shopping Agent — developer commands.
# Run inside the `voiceshop` conda env (see README). Override the interpreter with PY=...

PY ?= python
Q ?= Recommend an eco-friendly stainless-steel cleaner under fifteen dollars.
TAG ?= baseline

.DEFAULT_GOAL := help
.PHONY: help setup data preprocess index mcp discover app ask graph check-models \
        test test-slow test-live lint format notebook proofagent-context \
        eval-scenarios eval-rag eval-proofagent eval-proofagent-voice clean-logs

help: ## Show this help
	@awk 'BEGIN {FS = ":.*##"} /^[a-zA-Z_-]+:.*##/ {printf "  \033[36m%-22s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# --------------------------------------------------------------------------- setup & data
setup: ## Install the package with dev, provider and eval extras
	$(PY) -m pip install -e ".[dev,providers,eval]"

data: ## Fetch & verify raw data (Amazon Reviews 2023 cleaning slice + EPA CPDat)
	bash scripts/fetch_data.sh

preprocess: ## Build data/processed/{products,reviews}.parquet
	$(PY) scripts/match_cpdat_amazon.py data/external/meta_Health_and_Household.cleaning.jsonl \
		data/external/cpdat/cpdat_cleaning_composition.parquet data/interim/cpdat_amazon_matches.csv
	$(PY) -m shopagent.data.preprocess

index: ## Build the Chroma + BM25 index
	$(PY) -m shopagent.data.index

notebook: ## Regenerate and execute the data-ingestion notebook
	$(PY) scripts/make_notebook.py
	$(PY) -m jupyter nbconvert --to notebook --execute --inplace notebooks/01_data_ingestion.ipynb

# --------------------------------------------------------------------------- run
mcp: ## Start the MCP server (streamable HTTP on MCP_PORT)
	$(PY) -m shopagent.mcp_server --transport http

discover: ## List MCP tools/schemas; regenerate docs/MCP.md and the ProofAgent tools.json
	$(PY) scripts/mcp_discover.py

app: ## Start the Streamlit UI
	$(PY) -m streamlit run src/shopagent/app/streamlit_app.py

ask: ## Ask one question from the CLI: make ask Q="..."
	$(PY) -m shopagent ask "$(Q)"

graph: ## Print the LangGraph as Mermaid
	$(PY) -m shopagent graph --mermaid

check-models: ## List the Gemini models available to your key
	$(PY) scripts/check_models.py

# --------------------------------------------------------------------------- quality
test: ## Run the fast offline test-suite (no keys, no network, no model downloads)
	$(PY) -m pytest -m "not live and not slow"

test-slow: ## Also run tests that load local ML models (Whisper, sentence-transformers)
	$(PY) -m pytest -m "not live"

test-live: ## Run tests that need network / API keys
	$(PY) -m pytest -m live

lint: ## ruff + mypy
	$(PY) -m ruff check src tests scripts eval
	$(PY) -m ruff format --check src tests scripts eval
	$(PY) -m mypy src

format: ## Auto-format and fix lint
	$(PY) -m ruff format src tests scripts eval
	$(PY) -m ruff check --fix src tests scripts eval

# --------------------------------------------------------------------------- evaluation
proofagent-context: ## Rebuild the ProofAgent context/knowledge folders from prompts + data
	$(PY) scripts/build_proofagent_context.py

eval-scenarios: ## Scenario suite with stage attribution -> eval/results/
	$(PY) -m shopagent.evaluation.scenarios --tag $(TAG)

eval-rag: ## Retrieval evaluation (dense vs hybrid [vs rerank]) -> eval/results/
	$(PY) -m shopagent.evaluation.rag_eval --tag $(TAG)

eval-proofagent: proofagent-context ## ProofAgent harness, text mode
	bash eval/proofagent/run.sh text $(TAG)

eval-proofagent-voice: proofagent-context ## ProofAgent harness, voice mode (TTS -> ASR -> agent)
	bash eval/proofagent/run.sh voice $(TAG)

clean-logs: ## Delete runtime logs and synthesized audio
	rm -rf logs audio_out
