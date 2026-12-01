"""ProofAgent entry points: `AgentResult` → `AgentResponse` mapping and session handling."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest
from proofagent_harness import AgentResponse

from shopagent.config import PROJECT_ROOT
from shopagent.evaluation import proofagent_adapter
from shopagent.evaluation.proofagent_adapter import ProofAgentSession, to_agent_response
from shopagent.schemas import Evidence, ReviewSnippet, Transcript, TTSResult, WebHit
from tests.fakes import SAMPLE_PRODUCTS, FakeRunner, make_agent_result

ENTRY_DIR = PROJECT_ROOT / "eval" / "proofagent"
FAKE_WAV = b"RIFF$\x00\x00\x00WAVEfmt "


class FakeTTS:
    def __init__(self) -> None:
        self.texts: list[str] = []

    def synthesize(self, text: str, out_path: Path) -> TTSResult:
        self.texts.append(text)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(FAKE_WAV)
        return TTSResult(path=str(out_path), seconds=2.5, provider="fake")


class FakeASR:
    def __init__(self, text: str) -> None:
        self.text = text

    def transcribe(self, audio: bytes | Path) -> Transcript:
        return Transcript(text=self.text)


def load_entry(filename: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"entry_{filename}", ENTRY_DIR / filename)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_agent_entry_maps_tools_and_retrievals() -> None:
    runner = FakeRunner()
    session = ProofAgentSession(runner)

    response = session.respond("Recommend an eco-friendly stainless-steel cleaner under $15.")

    assert isinstance(response, AgentResponse)
    assert "[amz23:B004SC2G9O]" in response.text
    assert "Comparison table" in response.text
    [tool] = response.tools_called
    assert tool["name"] == "rag.search"
    assert tool["args"] == {"query": "stainless steel cleaner"}
    assert tool["result"]["status"] == "ok"
    assert tool["result"]["result_count"] == 3
    assert len(response.retrievals) == len(SAMPLE_PRODUCTS)
    first = response.retrievals[0]
    assert first["source"] == "amz23:B004SC2G9O"
    assert "$9.99" in first["chunk"]
    assert "4.4" in first["chunk"]
    assert first["score"] == pytest.approx(0.91)
    memory = response.memory_snapshot
    assert memory["intent"] == "product_search"
    assert memory["constraints"]["budget_max"] == 15
    assert memory["degraded"] is False
    assert runner.calls[0]["speak"] is False


def test_rag_tool_result_lists_the_products_it_returned() -> None:
    result = make_agent_result()
    record = result.tool_calls[0].model_copy(update={"sources": [SAMPLE_PRODUCTS[1].doc_id]})
    response = to_agent_response(result.model_copy(update={"tool_calls": [record]}))
    [product] = response.tools_called[0]["result"]["products"]
    assert product["doc_id"] == SAMPLE_PRODUCTS[1].doc_id
    assert product["price"] == SAMPLE_PRODUCTS[1].price


def test_tool_results_and_retrievals_carry_features_and_reviews() -> None:
    long_feature = "Removes water spots " + "and fingerprints " * 30
    product = SAMPLE_PRODUCTS[0].model_copy(
        update={
            "features": [long_feature, "Safe on stainless steel", "Streak-free", "Fresh scent"],
            "review_snippets": [
                ReviewSnippet(stars=5, text="Made my fridge shine. " * 20, helpful_vote=40),
                ReviewSnippet(stars=2, text="Leaves streaks on dark steel."),
                ReviewSnippet(stars=4, text="Works fine."),
            ],
        }
    )
    result = make_agent_result(evidence=Evidence(products=[product]))
    record = result.tool_calls[0].model_copy(update={"sources": [product.doc_id]})

    response = to_agent_response(result.model_copy(update={"tool_calls": [record]}))

    [facts] = response.tools_called[0]["result"]["products"]
    assert len(facts["features"]) == proofagent_adapter.MAX_FEATURES
    assert facts["features"][1:] == ["Safe on stainless steel", "Streak-free"]
    assert len(facts["features"][0]) <= proofagent_adapter.MAX_FACT_CHARS
    reviews = facts["review_snippets"]
    assert len(reviews) == proofagent_adapter.MAX_REVIEW_SNIPPETS
    assert reviews[1] == {"stars": 2, "text": "Leaves streaks on dark steel."}
    assert len(reviews[0]["text"]) <= proofagent_adapter.MAX_FACT_CHARS
    chunk = response.retrievals[0]["chunk"]
    assert "Safe on stainless steel" in chunk
    assert "Leaves streaks on dark steel." in chunk
    assert "Works fine." not in chunk  # compact: only the first snippets


def test_web_tool_result_lists_live_offers() -> None:
    result = make_agent_result()
    hit = WebHit(title="Weiman 12 oz", url="https://www.target.com/p/1", price=8.49)
    record = result.tool_calls[0].model_copy(
        update={"tool": "web.search", "sources": [hit.url], "args": {"query": "weiman price"}}
    )
    evidence = result.evidence.model_copy(update={"web": [hit]})
    response = to_agent_response(
        result.model_copy(update={"tool_calls": [record], "evidence": evidence})
    )
    [offer] = response.tools_called[0]["result"]["results"]
    assert offer == {
        "citation": "web:1",
        "title": "Weiman 12 oz",
        "url": "https://www.target.com/p/1",
        "price": 8.49,
        "availability": "unknown",
        "trust": "unverified",
    }


def test_session_keeps_one_thread_until_reset() -> None:
    runner = FakeRunner()
    session = ProofAgentSession(runner)
    session.respond("first")
    session.respond("second")
    session.reset()
    session.respond("third")
    threads = [call["thread_id"] for call in runner.calls]
    assert threads[0] == threads[1] != threads[2]


def test_falls_back_to_spoken_text_when_answer_is_empty() -> None:
    result = make_agent_result(answer_text="", table=[])
    assert to_agent_response(result).text == result.spoken_text


def test_agent_voice_round_trips_through_tts_and_runner(tmp_path: Path) -> None:
    runner = FakeRunner()
    tts = FakeTTS()
    session = ProofAgentSession(runner, tts=tts, audio_dir=tmp_path)
    response = session.respond_voice("Is Bar Keepers Friend safe on granite?")
    assert tts.texts == ["Is Bar Keepers Friend safe on granite?"]
    assert runner.calls[0]["audio"] == FAKE_WAV
    assert runner.calls[0]["text"] is None
    assert response.memory_snapshot["voice"]["input_audio_seconds"] == 2.5


def test_agent_voice_with_external_asr_sends_transcript(tmp_path: Path) -> None:
    runner = FakeRunner()
    session = ProofAgentSession(
        runner, tts=FakeTTS(), asr=FakeASR("is bar keepers friend safe"), audio_dir=tmp_path
    )
    response = session.respond_voice("Is Bar Keepers Friend safe?")
    assert runner.calls[0]["text"] == "is bar keepers friend safe"
    assert response.memory_snapshot["voice"]["heard"] == "is bar keepers friend safe"


def test_module_level_entry_points_use_the_default_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = FakeRunner()
    monkeypatch.setattr(proofagent_adapter, "default_session", lambda: ProofAgentSession(runner))
    entry = load_entry("agent_entry.py")
    response = entry.agent("glass cleaner under $10")
    assert isinstance(response, AgentResponse)
    assert runner.calls[0]["text"] == "glass cleaner under $10"
    assert callable(entry.reset)


def test_voice_entry_exports_agent_voice_as_agent() -> None:
    entry = load_entry("agent_entry_voice.py")
    assert entry.agent is proofagent_adapter.agent_voice
    assert entry.reset is proofagent_adapter.reset
