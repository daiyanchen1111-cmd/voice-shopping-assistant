"""Switch the model API chosen in the "Model API" dialog, for this session or this computer.

Pure logic without a Streamlit import: ``state`` is the browser session's state and
``process`` the override shared by every session of this server process (both mappings).
``streamlit_app`` reads the settings and the runner from ``state`` first, then from
``process``, then from the ``.env`` file.

A runner built here owns an in-process MCP server and its thread, so a runner that is
replaced or never used is closed. Runners this module did not build (the default runner,
a runner a test injected) are never closed.
"""

from __future__ import annotations

import dataclasses
import logging
import os
from collections.abc import Callable, Mapping, MutableMapping
from pathlib import Path
from typing import Final, Literal

from shopagent.app.env_file import update_env_file
from shopagent.app.model_config import (
    KEY_FIELDS,
    ModelChoice,
    env_updates,
    merged_settings,
    shadowing_env_vars,
)
from shopagent.config import Settings
from shopagent.logging_utils import redact

logger = logging.getLogger(__name__)

KeySource = Literal["env", "saved", "session"]

SETTINGS_KEY: Final = "settings"
RUNNER_KEY: Final = "runner"
SOURCE_KEY: Final = "model_source"
SESSION: Final = "session"
_SESSION_KEYS: Final = (SETTINGS_KEY, RUNNER_KEY, SOURCE_KEY)

NO_INDEX: Final = "Build the catalog first: run make data, then make preprocess index."
UNSAVABLE: Final = "That value can't be saved."
UNWRITABLE: Final = "Couldn't write the .env file on this computer."
SHADOWED: Final = "An environment variable overrides this key after restart."


def apply_model(
    choice: ModelChoice,
    *,
    state: MutableMapping[str, object],
    process: MutableMapping[str, object],
    base_settings: Settings,
    saved_settings: Settings,
    base_runner: object,
    env_path: Path,
    env_template: Path,
    build: Callable[[object, Settings], object],
    environ: Mapping[str, str] = os.environ,
) -> str | None:
    """Build a runner for ``choice`` and put it in effect.

    Without ``choice.remember`` the choice is merged into the settings in effect and the new
    settings and runner go into ``state`` (this browser session). With it the choice is merged
    into the saved settings, written to ``env_path``, and the settings and runner go into
    ``process``, replacing any session override. The only keys a remembered choice takes from
    this session are the ones typed in it (they differ from the saved ones) for the fields
    the choice leaves empty: its provider's key and, for another provider, the Google key.
    Those keys are written too, so no key given "for this session only" is shared unsaved,
    and keys the session merely inherited (``.env``, exported variables) are never rewritten.
    On failure nothing changes.

    Args:
        choice: What the dialog asked for.
        state: Session state.
        process: The process-level override.
        base_settings: The settings in effect, which a session-only choice is merged into.
        saved_settings: The settings kept for every session (the process override, else
            ``.env``), which a remembered choice is merged into.
        base_runner: The runner whose speech recognizer and prompts ``build`` may reuse.
        env_path: The local ``.env`` file.
        env_template: Copied first when ``env_path`` does not exist (``.env.example``).
        build: ``build(base_runner, settings)`` returns the new runner.
        environ: The process environment, checked for variables that override ``.env``.

    Returns:
        ``None`` when the choice is in effect; ``SHADOWED`` when it is in effect but an
        exported variable will override the saved value after a restart; otherwise why
        nothing changed (``NO_INDEX``, ``UNSAVABLE``, ``UNWRITABLE``).
    """
    if choice.remember:
        choice = _with_session_keys(choice, state, saved_settings)
    new = merged_settings(saved_settings if choice.remember else base_settings, choice)
    try:
        runner = build(base_runner, new)
    except FileNotFoundError:
        return NO_INDEX
    if not choice.remember:
        displaced = _session_runner(state)
        state[SETTINGS_KEY] = new
        state[RUNNER_KEY] = runner
        state[SOURCE_KEY] = SESSION
        _close(displaced, keep=(runner, base_runner))
        return None
    updates = env_updates(choice)
    try:
        update_env_file(env_path, updates, template=env_template)
    except (ValueError, OSError) as exc:
        logger.warning("Could not save the model choice: %s", redact(str(exc)))
        _close(runner, keep=(base_runner,))
        return UNSAVABLE if isinstance(exc, ValueError) else UNWRITABLE
    displaced_runners = (_session_runner(state), process.get(RUNNER_KEY))
    process[SETTINGS_KEY] = new
    process[RUNNER_KEY] = runner
    _drop_session_override(state)
    for displaced in displaced_runners:
        _close(displaced, keep=(runner, base_runner))
    return SHADOWED if shadowing_env_vars(updates, environ) else None


def reset_model(state: MutableMapping[str, object]) -> None:
    """Drop the session override ("Use .env settings"); ``process`` and ``.env`` stay."""
    displaced = _session_runner(state)
    _drop_session_override(state)
    _close(displaced)


def key_source(state: Mapping[str, object], process: Mapping[str, object]) -> KeySource:
    """Where the key in effect comes from: this session, this computer or the ``.env`` file."""
    if state.get(SOURCE_KEY) == SESSION:
        return "session"
    if SETTINGS_KEY in process:
        return "saved"
    return "env"


def _with_session_keys(
    choice: ModelChoice, state: Mapping[str, object], saved: Settings
) -> ModelChoice:
    """Fill the empty key fields of ``choice`` with keys typed in this session.

    Only with a session override, and only a key that differs from the saved one: the
    session settings also carry keys inherited from ``.env``, exported variables or the
    process override, which are already where they belong.
    """
    session = state.get(SETTINGS_KEY)
    if state.get(SOURCE_KEY) != SESSION or not isinstance(session, Settings):
        return choice

    def typed_here(field_name: str) -> str:
        value = _secret(session, field_name)
        return value if value and value != _secret(saved, field_name) else ""

    api_key, google_key = choice.api_key, choice.google_key
    field_name = KEY_FIELDS.get(choice.provider)
    if field_name is not None and not api_key.strip():
        api_key = typed_here(field_name)
    if choice.provider != "google_genai" and not google_key.strip():
        google_key = typed_here(KEY_FIELDS["google_genai"])
    return dataclasses.replace(choice, api_key=api_key, google_key=google_key)


def _secret(settings: Settings, field_name: str) -> str:
    value = getattr(settings, field_name)
    return value.get_secret_value() if value is not None else ""


def _session_runner(state: Mapping[str, object]) -> object | None:
    """The session's runner if this module built it (not one a caller injected)."""
    return state.get(RUNNER_KEY) if state.get(SOURCE_KEY) == SESSION else None


def _drop_session_override(state: MutableMapping[str, object]) -> None:
    for key in _SESSION_KEYS:
        state.pop(key, None)


def _close(runner: object | None, *, keep: tuple[object, ...] = ()) -> None:
    """Stop the tools of a runner nobody uses any more (its MCP thread and server)."""
    if runner is None or any(runner is kept for kept in keep):
        return
    toolbox = getattr(getattr(runner, "deps", None), "toolbox", None)
    close = getattr(toolbox, "close", None)
    if not callable(close):
        return
    try:
        close()
    except Exception as exc:  # a stuck old toolbox must not undo the switch
        logger.warning("Could not close the tools of a replaced runner: %s", redact(str(exc)))
