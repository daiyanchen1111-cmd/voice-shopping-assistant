"""Exception hierarchy of the application."""

from __future__ import annotations


class ShopAgentError(Exception):
    """Base class for every error raised by this package."""


class ConfigurationError(ShopAgentError):
    """A required setting, key or artefact (index, model) is missing or invalid."""


class LLMUnavailableError(ShopAgentError):
    """The LLM could not be reached or returned unusable output; the turn should degrade."""


class ToolUnavailableError(ShopAgentError):
    """The MCP server (or a tool backend) cannot be reached."""
