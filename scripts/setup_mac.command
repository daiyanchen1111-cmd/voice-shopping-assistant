#!/bin/bash
# One-time setup of the live demo on this Mac. Double-click it in Finder; it runs in Terminal.
# Safe to run again: every step checks first and skips what is already done.
# Your API keys are typed into hidden prompts and written only to .env; nothing prints them.

REPO_URL="https://github.com/daiyanchen1111-cmd/voice-shopping-assistant.git"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1
ENVF="$ROOT/.env"
CONDA_FALLBACKS="$HOME/miniconda3/bin/conda $HOME/anaconda3/bin/conda $HOME/miniforge3/bin/conda /opt/homebrew/Caskroom/miniconda/base/bin/conda /opt/miniconda3/bin/conda /opt/anaconda3/bin/conda"

step() { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }
ok() { printf '\033[32m✓ %s\033[0m\n' "$*"; }
warn() { printf '\033[33m! %s\033[0m\n' "$*"; }
getv() { grep -E "^$1=" "$ENVF" 2>/dev/null | tail -1 | cut -d= -f2-; }
setv() { touch "$ENVF"; sed -i '' "/^$1=/d" "$ENVF"; printf '%s=%s\n' "$1" "$2" >> "$ENVF"; }

step "Voice Shopping Agent setup in $ROOT"

# ------------------------------------------------------------------ 1. GitHub
step "1/5  Save the code to GitHub ($REPO_URL)"
PUSH_FAILED=0
if [ -d .git ]; then
  git config user.name >/dev/null 2>&1 || git config user.name "Philip Chen"
  git config user.email >/dev/null 2>&1 || git config user.email "daiyanchen1111-cmd@users.noreply.github.com"
  git add -A
  if git diff --cached --quiet; then
    ok "nothing new to commit"
  else
    git commit -q -m "Add ProofAgent Nano guardrail over MCP, track the data package, fix follow-ups" \
      -m "$(printf 'Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>\nClaude-Session: https://claude.ai/code/session_015EXumaCSUB33AVb173FvhW')" \
      && ok "committed"
  fi
  if [ "$(git remote get-url origin 2>/dev/null)" != "$REPO_URL" ]; then
    git remote get-url panshen >/dev/null 2>&1 || git remote rename origin panshen 2>/dev/null
    if git remote get-url origin >/dev/null 2>&1; then git remote set-url origin "$REPO_URL"; else git remote add origin "$REPO_URL"; fi
  fi
  if GIT_TERMINAL_PROMPT=0 git push -q -u origin main 2>/dev/null; then
    ok "pushed to GitHub"
  else
    if ! command -v gh >/dev/null 2>&1 && command -v brew >/dev/null 2>&1; then
      echo "Installing the GitHub CLI to sign in through your browser…"
      brew install gh >/dev/null
    fi
    if command -v gh >/dev/null 2>&1; then
      gh auth status -h github.com >/dev/null 2>&1 || gh auth login -h github.com -p https -w
      gh auth setup-git -h github.com >/dev/null 2>&1
      if git push -q -u origin main; then ok "pushed to GitHub"; else PUSH_FAILED=1; fi
    else
      echo "Sign in when git asks: Username = daiyanchen1111-cmd, Password = a token from"
      echo "https://github.com/settings/tokens/new (tick 'repo', then Generate token and paste it)."
      if git push -u origin main; then ok "pushed to GitHub"; else PUSH_FAILED=1; fi
    fi
  fi
  [ "$PUSH_FAILED" = 1 ] && warn "GitHub push did not go through; setup continues, and you can rerun this script later."
fi

# ------------------------------------------------------------------ 2. keys
step "2/5  API keys (typing is hidden; nothing is shown on screen)"
MODEL="$(getv LLM_MODEL)"; MODEL="${MODEL:-gemini-3.5-flash-lite}"
gemini_works() {
  [ -n "$1" ] || return 1
  CODE=$(curl -s -o /dev/null -w '%{http_code}' -H "x-goog-api-key: $1" -H 'Content-Type: application/json' \
    -d '{"contents":[{"parts":[{"text":"Reply with OK"}]}]}' \
    "https://generativelanguage.googleapis.com/v1beta/models/${MODEL}:generateContent")
  [ "$CODE" = 200 ]
}
KEY="$(getv GEMINI_API_KEY)"; [ -n "$KEY" ] || KEY="$(getv GOOGLE_API_KEY)"
if gemini_works "$KEY"; then
  ok "the Gemini key in .env works"
else
  warn "the Gemini key in .env does not work (HTTP ${CODE:-none}). Make your own at aistudio.google.com/apikey (opening it)."
  open "https://aistudio.google.com/apikey"
  while :; do
    read -r -s -p "Paste your Gemini API key and press Enter: " KEY; echo
    if gemini_works "$KEY"; then setv GEMINI_API_KEY "$KEY"; setv GOOGLE_API_KEY "$KEY"; ok "Gemini key works and is saved"; break; fi
    warn "that key did not work (HTTP ${CODE:-none}); paste it again, or press Ctrl+C to stop"
  done
fi
if [ -n "$(getv NANO_KEY)" ]; then
  ok "ProofAgent key already in .env"
else
  echo "ProofAgent key: on the API keys page, click Copy next to voice-shopping-demo (opening it)."
  open "https://app.proofagent.ai/api-keys"
  read -r -s -p "Paste your ProofAgent key (pa_nano_…) and press Enter: " NK; echo
  if [ -n "$NK" ]; then setv NANO_KEY "$NK"; ok "ProofAgent key saved"; else warn "no ProofAgent key given"; fi
fi
if [ -z "$(getv SERPER_API_KEY)" ]; then
  read -r -s -p "Optional, for fast live prices: paste a Serper key (serper.dev), or just press Enter to skip: " SK; echo
  [ -n "$SK" ] && setv SERPER_API_KEY "$SK" && ok "Serper key saved"
fi
setv GUARDRAIL_MODE enforce
setv LLM_TIMEOUT_S 8
ok "GUARDRAIL_MODE=enforce, LLM_TIMEOUT_S=8"

# ------------------------------------------------------------------ 3. Python environment
step "3/5  Python environment (first run: about 5-15 minutes, no input needed)"
CONDA_BIN="$(command -v conda 2>/dev/null)"
for c in $CONDA_FALLBACKS; do [ -z "$CONDA_BIN" ] && [ -x "$c" ] && CONDA_BIN="$c"; done
if [ -n "$CONDA_BIN" ]; then
  source "$("$CONDA_BIN" info --base)/etc/profile.d/conda.sh"
  conda env list | awk '{print $1}' | grep -qx voiceshop \
    || conda create -y -n voiceshop -c conda-forge --override-channels python=3.12
  conda activate voiceshop || { warn "could not activate the voiceshop conda env"; exit 1; }
  echo conda > .demo_env
else
  if ! command -v uv >/dev/null 2>&1; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
  fi
  [ -x .venv/bin/python ] || uv venv --seed --python 3.12 .venv
  source .venv/bin/activate
  echo venv > .demo_env
fi
ok "using $(python --version) at $(command -v python)"
python -m pip install -q --upgrade pip
make setup || { warn "the install failed: scroll up for the first error"; exit 1; }
ok "packages installed"

# ------------------------------------------------------------------ 4. checks
step "4/5  Checks"
python -m pytest -q -p no:cacheprovider tests/guardrail tests/agent/test_review_fixes.py && ok "guardrail and demo tests pass"
if python scripts/check_guardrail.py; then ok "ProofAgent guardrail is live"; else warn "guardrail check failed: check NANO_KEY and the Wi-Fi"; fi

# ------------------------------------------------------------------ 5. done
step "5/5  Done"
[ "$PUSH_FAILED" = 1 ] && warn "remember: GitHub push still needs a sign-in (rerun this script after signing in)"
echo "From now on, double-click scripts/start_demo.command to start the demo."
read -r -p "Start the demo now? [Y/n] " A
[ "${A:-Y}" = n ] || [ "${A:-Y}" = N ] || exec "$ROOT/scripts/start_demo.command"
