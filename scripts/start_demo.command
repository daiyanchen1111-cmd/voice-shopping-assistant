#!/bin/bash
# Start the live demo on this Mac: the MCP server in the background, the app in this window.
# Double-click it in Finder. Close this Terminal window (or press Ctrl+C) to stop both.

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1
CONDA_FALLBACKS="$HOME/miniconda3/bin/conda $HOME/anaconda3/bin/conda $HOME/miniforge3/bin/conda /opt/homebrew/Caskroom/miniconda/base/bin/conda /opt/miniconda3/bin/conda /opt/anaconda3/bin/conda"

if [ "$(cat .demo_env 2>/dev/null)" = venv ]; then
  source .venv/bin/activate
else
  CONDA_BIN="$(command -v conda 2>/dev/null)"
  for c in $CONDA_FALLBACKS; do [ -z "$CONDA_BIN" ] && [ -x "$c" ] && CONDA_BIN="$c"; done
  [ -n "$CONDA_BIN" ] || { echo "Run scripts/setup_mac.command first."; exit 1; }
  source "$("$CONDA_BIN" info --base)/etc/profile.d/conda.sh"
  conda activate voiceshop || { echo "Run scripts/setup_mac.command first."; exit 1; }
fi

PORT="$(grep -E '^MCP_PORT=' .env 2>/dev/null | tail -1 | cut -d= -f2)"; PORT="${PORT:-8765}"
lsof -ti "tcp:$PORT" 2>/dev/null | xargs kill 2>/dev/null
lsof -ti tcp:8501 2>/dev/null | xargs kill 2>/dev/null
mkdir -p logs

python -m shopagent.mcp_server --transport http > logs/mcp_server.log 2>&1 &
MCP_PID=$!
trap 'kill $MCP_PID 2>/dev/null' EXIT
for _ in $(seq 1 40); do nc -z 127.0.0.1 "$PORT" 2>/dev/null && break; sleep 1; done
if nc -z 127.0.0.1 "$PORT" 2>/dev/null; then
  printf '\033[32m✓ MCP server is up on port %s\033[0m (log: logs/mcp_server.log)\n' "$PORT"
else
  printf '\033[33m! MCP server did not start; see logs/mcp_server.log\033[0m\n'
fi
echo "Opening the app at http://localhost:8501 …"
python -m streamlit run src/shopagent/app/streamlit_app.py --server.port 8501
