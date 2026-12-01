"""Command-line interface.

Examples::

    python -m shopagent ask "Recommend an eco-friendly stainless-steel cleaner under $15"
    python -m shopagent ask --audio request.wav --no-speak
    python -m shopagent ask "a granite cleaner under $20" --json --no-speak
    python -m shopagent graph            # nodes and edges as plain text
    python -m shopagent graph --mermaid  # the same graph as a Mermaid diagram

Each ``ask`` runs one turn in a new process. Conversation memory (follow-ups such as "the
cheapest one") lives in the process, so it does not carry over between invocations; use
the Streamlit app, or one ``ShopAgentRunner`` in Python, for multi-turn conversations.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from shopagent.agent.console import format_result
from shopagent.agent.graph import render_edges, render_mermaid
from shopagent.agent.runner import build_runner
from shopagent.logging_utils import configure_logging

DEFAULT_THREAD: Final = "cli"


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI.

    Args:
        argv: Arguments without the program name (defaults to ``sys.argv[1:]``).

    Returns:
        The process exit code.
    """
    parser = _parser()
    args = parser.parse_args(argv)
    configure_logging("DEBUG" if args.verbose else "WARNING")
    if args.command == "graph":
        print(render_mermaid() if args.mermaid else render_edges())
        return 0
    if args.text is None and args.audio is None:
        parser.error("ask: give a text request or --audio PATH")
    audio = args.audio.read_bytes() if args.audio else None
    result = build_runner().run(
        text=None if audio else args.text,
        audio=audio,
        thread_id=args.thread,
        speak=not args.no_speak,
    )
    print(result.model_dump_json(indent=2) if args.json else format_result(result))
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="shopagent", description="Voice shopping assistant.")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    commands = parser.add_subparsers(dest="command", required=True)

    ask = commands.add_parser("ask", help="answer one request (text or audio)")
    ask.add_argument("text", nargs="?", help="the request, e.g. 'a granite cleaner under $20'")
    ask.add_argument("--audio", type=Path, help="WAV/MP3 file with a spoken request")
    ask.add_argument("--no-speak", action="store_true", help="skip text-to-speech")
    ask.add_argument(
        "--thread",
        default=DEFAULT_THREAD,
        help="conversation id recorded in the run log (memory does not outlive the process)",
    )
    ask.add_argument("--json", action="store_true", help="print the full AgentResult as JSON")

    graph = commands.add_parser("graph", help="print the LangGraph architecture")
    graph.add_argument(
        "--mermaid", action="store_true", help="print Mermaid instead of the plain edge list"
    )
    return parser


if __name__ == "__main__":
    sys.exit(main())
