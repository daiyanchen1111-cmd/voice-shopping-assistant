"""Command-line entry point of the MCP server.

Examples:
    ``python -m shopagent.mcp_server --transport http`` serves streamable HTTP on
    ``MCP_HOST:MCP_PORT`` (path taken from ``MCP_URL``, ``/mcp`` by default);
    ``python -m shopagent.mcp_server --transport stdio`` speaks MCP over stdin/stdout, for
    the MCP Inspector or a client that spawns the server.
"""

from __future__ import annotations

import argparse
import logging
from collections.abc import Sequence
from urllib.parse import urlsplit

from shopagent.config import Settings, get_settings
from shopagent.logging_utils import configure_logging
from shopagent.mcp_server import rag_tool
from shopagent.mcp_server.server import build_server

TRANSPORTS = ("http", "stdio")
DEFAULT_PATH = "/mcp"
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")

logger = logging.getLogger(__name__)


def parse_args(argv: Sequence[str] | None, settings: Settings) -> argparse.Namespace:
    """Parse the command line; defaults come from ``settings``.

    Args:
        argv: Arguments without the program name (``None`` reads ``sys.argv``).
        settings: Application settings providing the defaults.

    Returns:
        The parsed arguments.
    """
    parser = argparse.ArgumentParser(
        prog="python -m shopagent.mcp_server",
        description="Serve the rag.search and web.search MCP tools.",
    )
    parser.add_argument("--transport", choices=TRANSPORTS, default="http")
    parser.add_argument("--host", default=settings.mcp_host, help="HTTP bind address.")
    parser.add_argument("--port", type=int, default=settings.mcp_port, help="HTTP port.")
    parser.add_argument(
        "--path",
        default=urlsplit(settings.mcp_url).path or DEFAULT_PATH,
        help="HTTP endpoint path.",
    )
    parser.add_argument(
        "--warmup",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Load the catalog index before serving (default: on).",
    )
    parser.add_argument("--log-level", choices=LOG_LEVELS, default="INFO")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    """Start the MCP server with the requested transport."""
    settings = get_settings()
    args = parse_args(argv, settings)
    configure_logging(args.log_level)
    retriever = rag_tool.default_retriever(settings)
    if args.warmup:
        retriever.warm_up()
    server = build_server(settings, retriever=retriever)
    if args.transport == "stdio":
        server.run("stdio")
        return
    logger.info("Serving MCP tools on http://%s:%d%s", args.host, args.port, args.path)
    server.run("streamable-http", host=args.host, port=args.port, streamable_http_path=args.path)


if __name__ == "__main__":
    main()
