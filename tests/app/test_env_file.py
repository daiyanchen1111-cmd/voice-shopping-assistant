import os
import stat
from pathlib import Path

import pytest

from shopagent.app.env_file import update_env_file


def test_update_env_file_edits_in_place_and_keeps_comments(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(
        "# keys\nLLM_PROVIDER=google_genai   # which provider\nGOOGLE_API_KEY=\nOTHER=1\n"
    )
    update_env_file(env, {"LLM_PROVIDER": "openai", "OPENAI_API_KEY": "sk-test123"})
    text = env.read_text()
    assert "LLM_PROVIDER=openai   # which provider" in text
    assert "# keys" in text and "OTHER=1" in text and "GOOGLE_API_KEY=\n" in text
    assert text.rstrip().endswith("OPENAI_API_KEY=sk-test123")
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert [path.name for path in tmp_path.iterdir()] == [".env"]  # no temporary file left


def test_update_env_file_creates_from_template(tmp_path: Path) -> None:
    template = tmp_path / ".env.example"
    template.write_text("LLM_MODEL=a\nGEMINI_API_KEY=\n")
    update_env_file(tmp_path / ".env", {"LLM_MODEL": "b"}, template=template)
    assert (tmp_path / ".env").read_text() == "LLM_MODEL=b\nGEMINI_API_KEY=\n"
    assert template.read_text() == "LLM_MODEL=a\nGEMINI_API_KEY=\n"


def test_update_env_file_creates_a_new_file_without_template(tmp_path: Path) -> None:
    env = tmp_path / ".env"

    update_env_file(env, {"LLM_MODEL": "m"})

    assert env.read_text() == "LLM_MODEL=m\n"
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


@pytest.mark.parametrize("bad", ["a b", "a#b", 'a"b', "a'b", "a\nINJECT=1", "a\\b"])
def test_update_env_file_rejects_unsafe_values(tmp_path: Path, bad: str) -> None:
    env = tmp_path / ".env"
    env.write_text("LLM_MODEL=x\n")
    with pytest.raises(ValueError):
        update_env_file(env, {"LLM_MODEL": bad})
    assert env.read_text() == "LLM_MODEL=x\n"


def test_rejected_value_creates_no_env_file_from_template(tmp_path: Path) -> None:
    template = tmp_path / ".env.example"
    template.write_text("LLM_MODEL=a\n")

    with pytest.raises(ValueError):
        update_env_file(
            tmp_path / ".env", {"LLM_MODEL": "ok", "OPENAI_API_KEY": "s k"}, template=template
        )

    assert not (tmp_path / ".env").exists()
    assert [path.name for path in tmp_path.iterdir()] == [".env.example"]


def test_rejected_key_is_not_in_the_error_message(tmp_path: Path) -> None:
    with pytest.raises(ValueError) as error:
        update_env_file(tmp_path / ".env", {"OPENAI_API_KEY": "sk-secret value"})

    assert "sk-secret" not in str(error.value)
    assert "OPENAI_API_KEY" in str(error.value)


def test_comment_needs_whitespace_before_the_hash(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("LLM_MODEL = old#x   # note\nANSWER_MODEL=keep\n")

    update_env_file(env, {"LLM_MODEL": "new"})

    assert env.read_text() == "LLM_MODEL = new   # note\nANSWER_MODEL=keep\n"


def test_missing_final_newline_is_added_before_appending(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("OTHER=1")

    update_env_file(env, {"LLM_MODEL": "m"})

    assert env.read_text() == "OTHER=1\nLLM_MODEL=m\n"


def test_commented_out_line_is_not_edited(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("# OPENAI_API_KEY=\nXOPENAI_API_KEY=1\n")

    update_env_file(env, {"OPENAI_API_KEY": "sk-1"})

    assert env.read_text() == "# OPENAI_API_KEY=\nXOPENAI_API_KEY=1\nOPENAI_API_KEY=sk-1\n"


def test_failed_replace_keeps_the_file_and_removes_the_temporary_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = tmp_path / ".env"
    env.write_text("LLM_MODEL=x\n")

    def fail(*args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", fail)
    monkeypatch.setattr(os, "replace", fail)

    with pytest.raises(OSError, match="disk full"):
        update_env_file(env, {"LLM_MODEL": "y"})

    assert env.read_text() == "LLM_MODEL=x\n"
    assert [path.name for path in tmp_path.iterdir()] == [".env"]
