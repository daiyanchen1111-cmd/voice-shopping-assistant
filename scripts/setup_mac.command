#!/bin/bash
# One-time setup of the live demo on this Mac. Double-click it in Finder; it runs in Terminal.
# Safe to run again: every step checks first and skips what is already done.
# Keys already in .env are reused, so a copy of this folder with its .env asks for nothing.
# A key you do type goes into a hidden prompt and only into .env; nothing prints it.
# scripts/start_demo.command runs this by itself (SETUP_QUIET=1) on a Mac that has never run the demo.

REPO_URL="https://github.com/daiyanchen1111-cmd/voice-shopping-assistant.git"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1
ENVF="$ROOT/.env"
QUIET="${SETUP_QUIET:-0}"
CONDA_FALLBACKS="$HOME/miniconda3/bin/conda $HOME/anaconda3/bin/conda $HOME/miniforge3/bin/conda /opt/homebrew/Caskroom/miniconda/base/bin/conda /opt/miniconda3/bin/conda /opt/anaconda3/bin/conda"

step() { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }
ok() { printf '\033[32m✓ %s\033[0m\n' "$*"; }
warn() { printf '\033[33m! %s\033[0m\n' "$*"; }
# Like the app (python-dotenv): drop an inline ` # comment` and surrounding spaces.
getv() { grep -E "^$1=" "$ENVF" 2>/dev/null | tail -1 | cut -d= -f2- | sed -E 's/[[:space:]]+#.*$//; s/^[[:space:]]+//; s/[[:space:]]+$//'; }
setv() { touch "$ENVF"; sed -i '' "/^$1=/d" "$ENVF"; printf '%s=%s\n' "$1" "$2" >> "$ENVF"; }

step "Voice Shopping Agent setup in $ROOT"

# ------------------------------------------------------------------ 1. GitHub (maintainer's Mac only)
# Only a Mac with the git-ignored marker file .demo_push commits and pushes. Anyone else who runs
# this script (a teammate, a grader) skips this step and is never asked to sign in to GitHub.
# An optional, git-ignored .commit_message file supplies the next commit's message.
PUSH_FAILED=0
if [ "$QUIET" = 1 ] || [ ! -f .demo_push ]; then
  : # no marker: never commit or push
elif [ -d .git ] && command -v git >/dev/null 2>&1; then
  step "1/5  Save the code to GitHub ($REPO_URL)"
  git config user.name "Philip Chen"
  git config user.email "daiyanchen1111-cmd@users.noreply.github.com"
  MSG="Update the voice shopping demo"
  [ -s .commit_message ] && MSG="$(cat .commit_message)"
  git add -A
  if git diff --cached --quiet; then
    ok "nothing new to commit"
  else
    git commit -q -m "$MSG" \
      -m "$(printf 'Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>\nClaude-Session: https://claude.ai/code/session_015EXumaCSUB33AVb173FvhW')" \
      && ok "committed" && rm -f .commit_message
  fi
  if [ "$(git remote get-url origin 2>/dev/null)" != "$REPO_URL" ]; then
    git remote get-url panshen >/dev/null 2>&1 || git remote rename origin panshen 2>/dev/null
    if git remote get-url origin >/dev/null 2>&1; then git remote set-url origin "$REPO_URL"; else git remote add origin "$REPO_URL"; fi
  fi
  if [ "$(git rev-parse HEAD 2>/dev/null)" = "$(git rev-parse --verify -q origin/main 2>/dev/null)" ]; then
    ok "already on GitHub"
  elif GIT_TERMINAL_PROMPT=0 git push -q -u origin main 2>/dev/null; then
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
step "2/5  API keys (read from .env; you are asked only for a missing or broken key, and typing is hidden)"
MODEL="$(getv LLM_MODEL)"; MODEL="${MODEL:-gemini-3.5-flash-lite}"
gemini_code() {
  [ -n "$1" ] || { CODE=none; return; }
  CODE=$(curl -s -m 20 -o /dev/null -w '%{http_code}' -H "x-goog-api-key: $1" -H 'Content-Type: application/json' \
    -d '{"contents":[{"parts":[{"text":"Reply with OK"}]}]}' \
    "https://generativelanguage.googleapis.com/v1beta/models/${MODEL}:generateContent")
}
KEY="$(getv GEMINI_API_KEY)"; [ -n "$KEY" ] || KEY="$(getv GOOGLE_API_KEY)"
gemini_code "$KEY"
case "$CODE" in
  200) ok "the Gemini key in .env works" ;;
  429) warn "the Gemini key in .env works but is busy right now (HTTP 429); keeping it" ;;
  000) warn "could not reach Gemini (no internet?); keeping the key in .env" ;;
  *)
    warn "the Gemini key in .env does not work (HTTP $CODE). Make one at aistudio.google.com/apikey (opening it)."
    open "https://aistudio.google.com/apikey"
    for _ in 1 2 3; do
      read -r -s -p "Paste a Gemini API key and press Enter (or just press Enter to skip): " NEWKEY || break; echo
      [ -n "$NEWKEY" ] || break
      gemini_code "$NEWKEY"
      if [ "$CODE" = 200 ] || [ "$CODE" = 429 ]; then setv GEMINI_API_KEY "$NEWKEY"; setv GOOGLE_API_KEY "$NEWKEY"; ok "Gemini key works and is saved"; break; fi
      warn "that key did not work (HTTP $CODE)"
    done
    ;;
esac
if [ -n "$(getv NANO_KEY)" ]; then
  ok "ProofAgent key found in .env"
else
  echo "ProofAgent key: open app.proofagent.ai, then API keys in the left menu, then Copy next to voice-shopping-demo."
  open "https://app.proofagent.ai/"
  read -r -s -p "Paste the ProofAgent key (pa_nano_…) and press Enter: " NK; echo
  if [ -n "$NK" ]; then setv NANO_KEY "$NK"; ok "ProofAgent key saved"; else warn "no ProofAgent key given"; fi
fi
if [ -z "$(getv SERPER_API_KEY)" ] && [ "$QUIET" != 1 ] && [ ! -f .demo_noserper ]; then
  read -r -s -p "Optional, for fast live prices: paste a Serper key (serper.dev), or just press Enter to skip: " SK; echo
  if [ -n "$SK" ]; then setv SERPER_API_KEY "$SK"; ok "Serper key saved"; else touch .demo_noserper; fi
fi
setv GUARDRAIL_MODE enforce
setv LLM_TIMEOUT_S 15   # Gemini rejects deadlines under 10 s
ok "GUARDRAIL_MODE=enforce, LLM_TIMEOUT_S=15"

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
  VENV_DIR="$HOME/.venvs/voiceshop"   # outside this folder, so iCloud never syncs it
  if ! command -v uv >/dev/null 2>&1; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
  fi
  [ -x "$VENV_DIR/bin/python" ] || uv venv --seed --python 3.12 "$VENV_DIR" || { warn "could not create the Python environment"; exit 1; }
  source "$VENV_DIR/bin/activate"
  echo venv > .demo_env
fi
ok "using $(python --version) at $(command -v python)"
python -m pip install -q --upgrade pip
python -m pip install -e ".[dev,providers,eval]" || { warn "the install failed: scroll up for the first error"; exit 1; }
ok "packages installed"

# ------------------------------------------------------------------ 4. checks
step "4/5  Checks"
python -m pytest -q -p no:cacheprovider tests/guardrail tests/agent/test_review_fixes.py && ok "guardrail and demo tests pass"
if python scripts/check_guardrail.py; then ok "ProofAgent guardrail is live"; else warn "guardrail check failed: check NANO_KEY and the Wi-Fi"; fi

# ------------------------------------------------------------------ 5. done
step "5/5  Done"
[ "$QUIET" = 1 ] && exit 0
[ "$PUSH_FAILED" = 1 ] && warn "remember: GitHub push still needs a sign-in (rerun this script after signing in)"
echo "From now on, double-click scripts/start_demo.command to start the demo."
read -r -p "Start the demo now? [Y/n] " A
[ "${A:-Y}" = n ] || [ "${A:-Y}" = N ] || exec "$ROOT/scripts/start_demo.command"
