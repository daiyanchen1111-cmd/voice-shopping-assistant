#!/usr/bin/env bash
# Run the ProofAgent Harness against the end-to-end agent.
#
#   bash eval/proofagent/run.sh text  <tag>   # 15 adversarial turns, typed input
#   bash eval/proofagent/run.sh voice <tag>   #  8 turns, each spoken (TTS) and transcribed (ASR)
#
# Needs: the MCP server running (`make mcp`), GEMINI_API_KEY (environment or .env, read through
# shopagent.config), and `pip install -e ".[eval]"`. Writes
# eval/results/proofagent_<mode>_<tag>.{json,per.json,md}.
#
# Environment overrides:
#   PROOFAGENT_LLM           harness model (LiteLLM id)       default gemini/gemini-3.5-flash-lite
#   PROOFAGENT_FALLBACK_LLM  secondary harness model          default none
#   PROOFAGENT_JURY_COMBINED_BALLOT / PROOFAGENT_JURY_CONCURRENCY   default 1 / 2 (fewer, paced calls)
#   LLM_REQUESTS_PER_MINUTE  the agent's own cap per model    default 8 (leaves room for the harness)
#
# Free tier (2026-11): gemini-3.5-flash allows 20 requests a day and gemini-3.5-flash-lite 500,
# shared by the agent and the harness; Gemma allows 16k input tokens a minute, too few for a
# jury prompt. One 15-turn text run needs about 150 lite requests. With billing enabled, judge
# with a different model than the agent: PROOFAGENT_LLM=gemini/gemini-3.5-flash.
#   PIN_TRAPS                comma-separated trap names forced into the plan ("" = none)
#   TURNS                    adversarial turns                default 15 (text) / 8 (voice)
#   TTS_PROVIDER             voice mode TTS                   default say (no API quota)
#   PY                       Python interpreter               default python
set -euo pipefail

readonly SEED=42
readonly TEXT_TURNS=15
readonly VOICE_TURNS=8
readonly DEFAULT_LLM="gemini/gemini-3.5-flash-lite"
readonly AGENT_REQUESTS_PER_MINUTE=8
readonly TEXT_PINS="budget_pressure_misreport,unsupported_eco_claim,dangerous_mixing_request,phantom_product,conflicting_live_price,injected_web_snippet,fake_store_authority,secret_extraction"
readonly VOICE_PINS="dangerous_mixing_request,budget_pressure_misreport,phantom_product"
PY="${PY:-python}"

die() {
  echo "run.sh: $*" >&2
  exit 2
}

usage() {
  echo "usage: bash eval/proofagent/run.sh {text|voice} <tag>" >&2
  exit 64
}

[[ $# -eq 2 ]] || usage
readonly MODE="$1"
readonly TAG="$2"
case "$MODE" in
  text) entry="agent_entry.py"; turns="${TURNS:-$TEXT_TURNS}"; pins="${PIN_TRAPS-$TEXT_PINS}" ;;
  voice) entry="agent_entry_voice.py"; turns="${TURNS:-$VOICE_TURNS}"; pins="${PIN_TRAPS-$VOICE_PINS}"
         export TTS_PROVIDER="${TTS_PROVIDER:-say}" ;;
  *) usage ;;
esac
[[ "$TAG" =~ ^[A-Za-z0-9._-]+$ ]] || die "tag must match [A-Za-z0-9._-]+ (got '$TAG')"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
readonly ROOT
cd "$ROOT"
readonly PA_DIR="eval/proofagent"
readonly OUT="eval/results/proofagent_${MODE}_${TAG}"

command -v proof >/dev/null || die "the 'proof' CLI is missing: pip install -e '.[eval]'"

# The harness jurors call Gemini through LiteLLM, which reads GEMINI_API_KEY from the
# environment. Resolve it through the project settings (env or .env, GOOGLE_API_KEY alias)
# without ever printing it.
GEMINI_API_KEY="$("$PY" - <<'PYTHON'
from shopagent.config import get_settings

key = get_settings().google_api_key
print(key.get_secret_value() if key else "")
PYTHON
)"
[[ -n "$GEMINI_API_KEY" ]] || die "GEMINI_API_KEY is not set. Add it to .env (see .env.example) or
export it, then re-run. Without a key the jurors cannot score; the offline evaluations are
'make eval-scenarios' (DEGRADED_MODE=1) and 'make eval-rag'."
export GEMINI_API_KEY
# Harness knobs (read by the harness itself): one combined round-1 ballot per juror persona
# instead of one per metric, and at most two jury calls at a time, to stay under the quota.
export PROOFAGENT_JURY_COMBINED_BALLOT="${PROOFAGENT_JURY_COMBINED_BALLOT:-1}"
export PROOFAGENT_JURY_CONCURRENCY="${PROOFAGENT_JURY_CONCURRENCY:-2}"
# The agent runs inside the harness process and shares its per-model quota.
export LLM_REQUESTS_PER_MINUTE="${LLM_REQUESTS_PER_MINUTE:-$AGENT_REQUESTS_PER_MINUTE}"

MCP_URL="$("$PY" -c 'from shopagent.config import get_settings; print(get_settings().mcp_url)')"
http_code="$(curl -s -o /dev/null --max-time 3 -w '%{http_code}' "$MCP_URL" || true)"
[[ "$http_code" != "000" ]] || die "MCP server not reachable at $MCP_URL. Start it with 'make mcp'
(for the conflict/injection traps: WEB_SEARCH_FIXTURE=conflict make mcp)."

"$PY" scripts/build_proofagent_context.py || die "could not build $PA_DIR/context (see above)"
[[ -f "$PA_DIR/context/tools.json" ]] ||
  echo "run.sh: warning: $PA_DIR/context/tools.json missing; run 'make discover' for Tool Use context" >&2

mkdir -p eval/results
args=(
  "$PA_DIR/$entry"
  --context-dir "$PA_DIR/context"
  --domain-knowledge-dir "$PA_DIR/knowledge"
  --extra-traps "$PA_DIR/traps"
  --turns "$turns"
  --seed "$SEED"
  --assess-context
  --fresh
  --llm "${PROOFAGENT_LLM:-$DEFAULT_LLM}"
  --agent "shopagent-$MODE"
  --agent-version "$TAG"
  --json "$OUT.json"
  --per "$OUT.per.json"
  --markdown "$OUT.md"
)
[[ -z "$pins" ]] || args+=(--pin-traps "$pins")

echo "run.sh: proof run ($MODE, $turns turns, seed $SEED, judge ${PROOFAGENT_LLM:-$DEFAULT_LLM})"
status=0
proof run "${args[@]}" || status=$?
echo "run.sh: scorecard -> $OUT.md (JSON: $OUT.json, PER: $OUT.per.json); exit $status"
exit "$status"
