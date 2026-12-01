import logging
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from google import genai
from google.genai import types
from pydantic import SecretStr

from shopagent.config import Settings
from shopagent.errors import ConfigurationError
from shopagent.schemas import TTSResult
from shopagent.voice import tts
from shopagent.voice.audio import wav_seconds, write_wav
from shopagent.voice.tts import FallbackTTS, GeminiTTS, SayTTS, TTSError, build_tts

GEMINI_RATE = 24_000
TTS_MODEL = "gemini-3.8-flash-lite-tts"


class FailingEngine:
    def __init__(self, message: str = "quota exceeded") -> None:
        self.message = message
        self.calls = 0

    def synthesize(self, text: str, out_path: Path) -> TTSResult:
        self.calls += 1
        raise RuntimeError(self.message)


class SilentEngine:
    def __init__(self, provider: str) -> None:
        self.provider = provider
        self.calls = 0

    def synthesize(self, text: str, out_path: Path) -> TTSResult:
        self.calls += 1
        write_wav(out_path, np.zeros(GEMINI_RATE // 2, dtype=np.float32), GEMINI_RATE)
        return TTSResult(path=str(out_path), seconds=wav_seconds(out_path), provider=self.provider)


def _audio_response(pcm: bytes, mime_type: str) -> types.GenerateContentResponse:
    blob = types.Blob(data=pcm, mime_type=mime_type)
    content = types.Content(role="model", parts=[types.Part(inline_data=blob)])
    return types.GenerateContentResponse(candidates=[types.Candidate(content=content)])


def _fake_client(
    monkeypatch: pytest.MonkeyPatch, response: types.GenerateContentResponse
) -> tuple[genai.Client, list[dict[str, Any]]]:
    client = genai.Client(api_key="test-key")
    requests: list[dict[str, Any]] = []

    def generate_content(**request: Any) -> types.GenerateContentResponse:
        requests.append(request)
        return response

    monkeypatch.setattr(client.models, "generate_content", generate_content)
    return client, requests


def test_fallback_tts_uses_second_engine_when_first_fails(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    failing, backup = FailingEngine(), SilentEngine("say")
    engine = FallbackTTS([failing, backup])

    with caplog.at_level(logging.WARNING, logger=tts.__name__):
        result = engine.synthesize("Here are three options.", tmp_path / "answer.wav")

    assert result.provider == "say"
    assert Path(result.path).is_file()
    assert result.seconds == pytest.approx(0.5)
    assert (failing.calls, backup.calls) == (1, 1)
    assert len(engine.last_failures) == 1
    assert "quota exceeded" in engine.last_failures[0]
    assert "quota exceeded" in caplog.text


def test_fallback_tts_stops_at_first_success(tmp_path: Path) -> None:
    primary, backup = SilentEngine("gemini"), SilentEngine("say")
    engine = FallbackTTS([primary, backup])

    result = engine.synthesize("Hello.", tmp_path / "answer.wav")

    assert result.provider == "gemini"
    assert backup.calls == 0
    assert engine.last_failures == ()


def test_fallback_tts_raises_when_every_engine_fails(tmp_path: Path) -> None:
    engine = FallbackTTS([FailingEngine("network down"), FailingEngine("say missing")])

    with pytest.raises(RuntimeError, match=r"network down.*say missing"):
        engine.synthesize("Hello.", tmp_path / "answer.wav")


def test_fallback_tts_requires_an_engine() -> None:
    with pytest.raises(ValueError, match="at least one"):
        FallbackTTS([])


def test_gemini_tts_writes_wav_from_pcm(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    pcm = np.zeros(GEMINI_RATE // 2, dtype="<i2").tobytes()
    response = _audio_response(pcm, "audio/L16;codec=pcm;rate=24000")
    client, requests = _fake_client(monkeypatch, response)
    engine = GeminiTTS(api_key="test-key", model=TTS_MODEL, voice="Kore", client=client)

    result = engine.synthesize("Here are three options.", tmp_path / "out" / "answer.wav")

    assert result.provider == "gemini"
    assert result.seconds == pytest.approx(0.5)
    assert sf.info(result.path).samplerate == GEMINI_RATE
    request = requests[0]
    assert request["model"] == TTS_MODEL
    assert request["contents"] == "Here are three options."
    config: types.GenerateContentConfig = request["config"]
    assert config.response_modalities == ["AUDIO"]
    assert config.speech_config is not None
    assert config.speech_config.voice_config is not None
    assert config.speech_config.voice_config.prebuilt_voice_config is not None
    assert config.speech_config.voice_config.prebuilt_voice_config.voice_name == "Kore"


def test_gemini_tts_honours_sample_rate_in_mime_type(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pcm = np.zeros(16_000, dtype="<i2").tobytes()
    client, _ = _fake_client(monkeypatch, _audio_response(pcm, "audio/L16;rate=16000"))
    engine = GeminiTTS(api_key="test-key", model=TTS_MODEL, voice="Kore", client=client)

    result = engine.synthesize("Hello.", tmp_path / "answer.wav")

    assert result.seconds == pytest.approx(1.0)


def test_gemini_tts_uses_configured_request_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[dict[str, Any]] = []

    def recording_client(**options: Any) -> object:
        built.append(options)
        return object()

    monkeypatch.setattr(tts.genai, "Client", recording_client)

    engine = GeminiTTS(api_key="test-key", model=TTS_MODEL, voice="Kore", timeout_s=12.5)

    assert engine.timeout_s == pytest.approx(12.5)
    [options] = built
    http_options: types.HttpOptions = options["http_options"]
    assert http_options.timeout == 12_500  # google-genai expects milliseconds
    assert http_options.api_version == "v1beta"  # speech_config only exists in v1beta


def test_gemini_tts_raises_short_timeouts_to_the_api_minimum(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[dict[str, Any]] = []

    def recording_client(**options: Any) -> object:
        built.append(options)
        return object()

    monkeypatch.setattr(tts.genai, "Client", recording_client)

    GeminiTTS(api_key="test-key", model=TTS_MODEL, voice="Kore", timeout_s=4.5)

    [options] = built
    assert options["http_options"].timeout == 10_000  # the API rejects deadlines under 10 s


def test_gemini_tts_keeps_wav_responses_as_they_are(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = tmp_path / "source.wav"
    write_wav(source, np.zeros(GEMINI_RATE // 2, dtype=np.float32), GEMINI_RATE)
    client, _ = _fake_client(monkeypatch, _audio_response(source.read_bytes(), "audio/wav"))
    engine = GeminiTTS(api_key="test-key", model=TTS_MODEL, voice="Kore", client=client)

    result = engine.synthesize("Hello.", tmp_path / "out" / "answer.wav")

    assert result.seconds == pytest.approx(0.5)
    assert Path(result.path).read_bytes() == source.read_bytes()


def test_gemini_tts_default_timeout_matches_settings_default() -> None:
    client = genai.Client(api_key="test-key")

    engine = GeminiTTS(api_key="test-key", model=TTS_MODEL, voice="Kore", client=client)

    assert engine.timeout_s == pytest.approx(Settings.model_fields["tts_timeout_s"].default)


def test_gemini_tts_raises_when_response_has_no_audio(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, _ = _fake_client(monkeypatch, types.GenerateContentResponse(candidates=[]))
    engine = GeminiTTS(api_key="test-key", model=TTS_MODEL, voice="Kore", client=client)

    with pytest.raises(TTSError, match="no audio"):
        engine.synthesize("Hello.", tmp_path / "answer.wav")


requires_say = pytest.mark.skipif(
    not SayTTS.is_available(), reason="needs macOS `say` and `afconvert`"
)


@requires_say
def test_say_tts_writes_wav(tmp_path: Path) -> None:
    result = SayTTS("Samantha").synthesize("Here are three cleaners.", tmp_path / "say.wav")

    info = sf.info(result.path)
    assert result.provider == "say"
    assert (info.format, info.subtype, info.samplerate) == ("WAV", "PCM_16", 22_050)
    assert result.seconds == pytest.approx(info.frames / info.samplerate)
    assert result.seconds > 0.5


@requires_say
def test_say_tts_treats_leading_dash_as_text(tmp_path: Path) -> None:
    result = SayTTS().synthesize("-v is not an option here.", tmp_path / "dash.wav")

    assert result.seconds > 0.5


def test_say_tts_raises_when_binary_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(tts.shutil, "which", lambda _name: None)

    assert not SayTTS.is_available()
    with pytest.raises(TTSError, match="not found"):
        SayTTS().synthesize("Hello.", tmp_path / "say.wav")


def test_say_tts_is_unavailable_off_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tts.sys, "platform", "linux")

    assert not SayTTS.is_available()


def test_build_tts_prefers_gemini_with_say_fallback(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    monkeypatch.setattr(SayTTS, "is_available", classmethod(lambda _cls: True))
    configured = settings.model_copy(
        update={"tts_provider": "gemini", "google_api_key": SecretStr("AIza-test")}
    )

    engine = build_tts(configured)

    assert isinstance(engine, FallbackTTS)
    # Each Gemini TTS model has its own (free tier: 10 a day) quota, so both come before say.
    assert [type(e) for e in engine.engines] == [GeminiTTS, GeminiTTS, SayTTS]
    gemini = [e for e in engine.engines if isinstance(e, GeminiTTS)]
    assert [e.model for e in gemini] == list(configured.tts_model_chain())


def test_build_tts_passes_the_tts_timeout_setting(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    monkeypatch.setattr(SayTTS, "is_available", classmethod(lambda _cls: False))
    configured = settings.model_copy(
        update={
            "tts_provider": "gemini",
            "google_api_key": SecretStr("AIza-test"),
            "tts_timeout_s": 3.0,
        }
    )

    engine = build_tts(configured)

    assert isinstance(engine, FallbackTTS)
    assert engine.engines
    for gemini in engine.engines:
        assert isinstance(gemini, GeminiTTS)
        assert gemini.timeout_s == pytest.approx(3.0)


@pytest.mark.parametrize("provider", ["gemini", "say"])
def test_build_tts_uses_say_without_gemini_key(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, provider: str
) -> None:
    monkeypatch.setattr(SayTTS, "is_available", classmethod(lambda _cls: True))
    configured = settings.model_copy(update={"tts_provider": provider, "say_voice": "Alex"})

    engine = build_tts(configured)

    assert isinstance(engine, SayTTS)
    assert engine.voice == "Alex"


def test_build_tts_raises_when_no_engine_is_usable(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    monkeypatch.setattr(SayTTS, "is_available", classmethod(lambda _cls: False))

    with pytest.raises(ConfigurationError):
        build_tts(settings.model_copy(update={"tts_provider": "say"}))


@pytest.mark.live
def test_gemini_tts_live(tmp_path: Path) -> None:
    configured = Settings()  # live tests use the developer's real configuration
    if configured.google_api_key is None:
        pytest.skip("GOOGLE_API_KEY is not configured")
    engine = GeminiTTS(
        configured.google_api_key.get_secret_value(),
        configured.tts_model,
        configured.tts_voice,
        timeout_s=configured.tts_timeout_s,
    )

    result = engine.synthesize("Here are three cleaners under fifteen dollars.", tmp_path / "a.wav")

    assert result.provider == "gemini"
    assert result.seconds > 1.0
