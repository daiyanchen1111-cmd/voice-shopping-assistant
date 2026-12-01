import json
from pathlib import Path

import pytest

from shopagent import __main__ as cli
from shopagent.agent.console import format_result
from tests.fakes import FakeRunner, make_agent_result


@pytest.fixture
def fake_runner(monkeypatch: pytest.MonkeyPatch) -> FakeRunner:
    runner = FakeRunner()
    monkeypatch.setattr(cli, "build_runner", lambda settings=None: runner)
    return runner


def test_graph_mermaid_needs_no_services(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["graph", "--mermaid"]) == 0

    output = capsys.readouterr().out
    assert output.lstrip().startswith(("graph", "---", "%%"))
    for node in ("transcribe", "router", "planner", "retriever", "fallback_answer", "synthesize"):
        assert node in output


def test_ask_prints_json(fake_runner: FakeRunner, capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = cli.main(["ask", "a glass cleaner", "--json", "--no-speak", "--thread", "t9"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["user_text"] == "a glass cleaner"
    assert fake_runner.calls == [
        {"text": "a glass cleaner", "audio": None, "thread_id": "t9", "speak": False}
    ]


def test_ask_with_audio_reads_the_file(
    fake_runner: FakeRunner, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF-audio")

    cli.main(["ask", "--audio", str(clip)])

    assert fake_runner.calls[0]["audio"] == b"RIFF-audio"
    assert fake_runner.calls[0]["text"] is None
    assert "Transcript" in capsys.readouterr().out


def test_ask_requires_text_or_audio(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["ask"])


def test_format_result_shows_every_section() -> None:
    result = make_agent_result(audio_path="/tmp/answer.wav", audio_seconds=9.5)

    text = format_result(result)

    for expected in (
        "Transcript",
        "Intent",
        "product_search",
        "budget≤$15",
        "All-Clad",
        "$9.99",
        "amz23:B004SC2G9O",
        "Spoken",
        "/tmp/answer.wav",
        "router",
        "8400 ms",
    ):
        assert expected in text


def test_graph_without_mermaid_prints_the_edge_list(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["graph"]) == 0

    output = capsys.readouterr().out
    assert not output.lstrip().startswith(("graph", "---", "%%"))
    assert "router --unsafe--> safety_response" in output
    assert "planner --> retriever" in output


def test_cli_help_does_not_promise_memory_across_invocations() -> None:
    assert cli.__doc__ is not None
    assert '"the cheapest one" --thread' not in cli.__doc__
    assert "process" in cli.__doc__
