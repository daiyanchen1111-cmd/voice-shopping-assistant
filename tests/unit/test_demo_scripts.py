"""The Mac demo scripts read ``.env`` the same way the app does (inline comments dropped)."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from shopagent.config import PROJECT_ROOT

SCRIPTS = PROJECT_ROOT / "scripts"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _script_line(script: str, pattern: str) -> str:
    """The single line of ``scripts/<script>`` that matches ``pattern``."""
    lines = (SCRIPTS / script).read_text().splitlines()
    found = [line for line in lines if re.search(pattern, line)]
    assert len(found) == 1, f"expected one line matching {pattern!r} in {script}"
    return found[0]


def _bash(code: str, cwd: Path) -> str:
    done = subprocess.run(["bash", "-c", code], cwd=cwd, capture_output=True, text=True, check=True)
    return done.stdout.rstrip("\n")


def _getv(env: Path, name: str) -> str:
    getv = _script_line("setup_mac.command", r"^getv\(\)")
    return _bash(f'ENVF="{env}"\n{getv}\nprintf "[%s]" "$(getv {name})"', env.parent)


def test_getv_reads_the_copied_template_like_the_app(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    shutil.copy(PROJECT_ROOT / ".env.example", env)  # README: cp .env.example .env
    assert _getv(env, "LLM_MODEL") == "[gemini-3.5-flash-lite]"
    assert _getv(env, "NANO_KEY") == "[]"  # empty value + inline comment is still unset
    assert _getv(env, "GEMINI_API_KEY") == "[]"
    assert _getv(env, "LLM_TIMEOUT_S") == "[15]"


def test_getv_keeps_values_and_takes_the_last_line(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(
        "NANO_KEY=pa_nano_old\n"
        "NANO_KEY=pa_nano_abc123   # pasted by setup\n"
        "URL=http://x/y#frag\n"  # no whitespace before '#': part of the value
        "MISSING_NOT_HERE=1\n"
    )
    assert _getv(env, "NANO_KEY") == "[pa_nano_abc123]"
    assert _getv(env, "URL") == "[http://x/y#frag]"
    assert _getv(env, "OTHER") == "[]"


def test_start_demo_reads_mcp_port_without_its_comment(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("MCP_PORT=9001   # standalone server\n")
    port = _script_line("start_demo.command", r"^PORT=")
    assert _bash(f'{port}\nprintf "[%s]" "$PORT"', tmp_path) == "[9001]"
