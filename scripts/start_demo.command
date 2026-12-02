#!/bin/bash
# One click to run the live demo: double-click it in Finder.
# The API keys come from the .env file in this folder, so nothing is typed.
# On a Mac that has never run the demo, it first installs everything (about 5-15 minutes, once).
# Close this Terminal window (or press Ctrl+C) to stop the demo.

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1
CONDA_FALLBACKS="$HOME/miniconda3/bin/conda $HOME/anaconda3/bin/conda $HOME/miniforge3/bin/conda /opt/homebrew/Caskroom/miniconda/base/bin/conda /opt/miniconda3/bin/conda /opt/anaconda3/bin/conda"

activate_env() {
  if [ "$(cat .demo_env 2>/dev/null)" = venv ]; then
    [ -x "$HOME/.venvs/voiceshop/bin/python" ] || return 1
    source "$HOME/.venvs/voiceshop/bin/activate"
  else
    CONDA_BIN="$(command -v conda 2>/dev/null)"
    for c in $CONDA_FALLBACKS; do [ -z "$CONDA_BIN" ] && [ -x "$c" ] && CONDA_BIN="$c"; done
    [ -n "$CONDA_BIN" ] || return 1
    source "$("$CONDA_BIN" info --base)/etc/profile.d/conda.sh"
    conda activate voiceshop 2>/dev/null || return 1
  fi
  python -c "import shopagent, streamlit" >/dev/null 2>&1
}

if ! activate_env; then
  printf '\033[1;36m== First run on this Mac: setting everything up (about 5-15 minutes, only once)\033[0m\n'
  if ! SETUP_QUIET=1 bash "$ROOT/scripts/setup_mac.command" || ! activate_env; then
    printf '\033[31mSetup did not finish: scroll up for the first error.\033[0m\n'
    read -r -p "Press Enter to close this window."
    exit 1
  fi
fi

PORT="$(grep -E '^MCP_PORT=' .env 2>/dev/null | tail -1 | cut -d= -f2- | sed -E 's/[[:space:]]+#.*$//; s/^[[:space:]]+//; s/[[:space:]]+$//')"; PORT="${PORT:-8765}"
for p in "$PORT" 8501; do   # stop an old copy of the demo, then wait until its port is free
  lsof -ti "tcp:$p" 2>/dev/null | xargs kill 2>/dev/null
  for _ in $(seq 1 30); do lsof -ti "tcp:$p" -sTCP:LISTEN >/dev/null 2>&1 || break; sleep 0.5; done
done
mkdir -p logs

python -m shopagent.mcp_server --transport http > logs/mcp_server.log 2>&1 &
MCP_PID=$!
trap 'kill $MCP_PID 2>/dev/null' EXIT
for _ in $(seq 1 120); do nc -z 127.0.0.1 "$PORT" 2>/dev/null && break; sleep 1; done
if nc -z 127.0.0.1 "$PORT" 2>/dev/null; then
  printf '\033[32m✓ MCP server is up on port %s\033[0m (log: logs/mcp_server.log)\n' "$PORT"
else
  printf '\033[33m! MCP server did not start; see logs/mcp_server.log\033[0m\n'
fi
echo "Opening the app at http://localhost:8501 … keep this window open during the demo."
python -m streamlit run src/shopagent/app/streamlit_app.py --server.port 8501
