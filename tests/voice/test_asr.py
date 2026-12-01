import io
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from shopagent.config import Settings
from shopagent.schemas import Transcript, TranscriptSegment
from shopagent.voice import asr
from shopagent.voice.asr import DOMAIN_PROMPT, WhisperASR
from shopagent.voice.audio import ASR_SAMPLE_RATE
from shopagent.voice.confidence import is_low_confidence
from shopagent.voice.tts import SayTTS

SPOKEN_REQUEST = "Recommend an eco friendly stainless steel cleaner under fifteen dollars"


def _wav_bytes(samples: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    sf.write(buffer, samples, ASR_SAMPLE_RATE, format="WAV", subtype="PCM_16")
    return buffer.getvalue()


def _tone_wav(seconds: float) -> bytes:
    t = np.arange(int(seconds * ASR_SAMPLE_RATE)) / ASR_SAMPLE_RATE
    return _wav_bytes((0.3 * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32))


def _silent_wav(seconds: float) -> bytes:
    return _wav_bytes(np.zeros(int(seconds * ASR_SAMPLE_RATE), dtype=np.float32))


@dataclass(frozen=True)
class FakeSegment:
    start: float
    end: float
    text: str
    avg_logprob: float
    no_speech_prob: float


@dataclass(frozen=True)
class FakeInfo:
    language: str = "en"


@dataclass
class FakeWhisperFactory:
    """Stands in for ``faster_whisper.WhisperModel``; records loads and decode options."""

    segments: list[FakeSegment] = field(default_factory=list)
    load_delay_s: float = 0.0
    loads: list[tuple[str, str, str]] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __call__(self, model_size: str, *, device: str, compute_type: str) -> "FakeWhisperFactory":
        time.sleep(self.load_delay_s)
        with self._lock:
            self.loads.append((model_size, device, compute_type))
        return self

    def transcribe(
        self, audio: np.ndarray, **options: Any
    ) -> tuple[Iterator[FakeSegment], FakeInfo]:
        with self._lock:
            self.calls.append({"samples": audio.size, **options})
        return iter(self.segments), FakeInfo()


@pytest.fixture
def fake_whisper(monkeypatch: pytest.MonkeyPatch) -> FakeWhisperFactory:
    factory = FakeWhisperFactory(
        segments=[
            FakeSegment(0.0, 1.0, " Recommend a", avg_logprob=-0.2, no_speech_prob=0.1),
            FakeSegment(1.0, 4.0, " stainless cleaner. ", avg_logprob=-0.6, no_speech_prob=0.3),
        ]
    )
    monkeypatch.setattr(asr, "WhisperModel", factory)
    return factory


@pytest.fixture
def forbid_model_load(monkeypatch: pytest.MonkeyPatch) -> None:
    def _explode(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the Whisper model must not be loaded for this input")

    monkeypatch.setattr(asr, "WhisperModel", _explode)


@pytest.mark.parametrize(
    ("transcript", "expected"),
    [
        (Transcript(text="find a granite cleaner", avg_logprob=-0.3, no_speech_prob=0.1), False),
        (Transcript(text="find a granite cleaner", avg_logprob=-1.0, no_speech_prob=0.6), False),
        (Transcript(text="find a granite cleaner", avg_logprob=-1.2, no_speech_prob=0.1), True),
        # A high no-speech probability with confident decoding is speech (Whisper's own rule;
        # macOS `say` audio scores 0.7-0.9 on word-perfect transcripts).
        (Transcript(text="find a granite cleaner", avg_logprob=-0.3, no_speech_prob=0.8), False),
        (Transcript(text="thank you", avg_logprob=-0.7, no_speech_prob=0.8), True),
        (Transcript(text="   ", avg_logprob=-0.1, no_speech_prob=0.0), True),
    ],
    ids=[
        "confident",
        "at-thresholds",
        "low-logprob",
        "no-speech-but-confident",
        "likely-no-speech",
        "empty-text",
    ],
)
def test_low_confidence_rules(transcript: Transcript, expected: bool) -> None:
    assert is_low_confidence(transcript) is expected


@pytest.mark.usefixtures("forbid_model_load")
def test_silence_is_low_confidence() -> None:
    transcript = WhisperASR("small.en").transcribe(_silent_wav(1.0))

    assert transcript.text == ""
    assert transcript.segments == []
    assert transcript.duration_s == pytest.approx(1.0)
    assert is_low_confidence(transcript)


@pytest.mark.usefixtures("forbid_model_load")
@pytest.mark.parametrize("payload", [b"", b"RIFF-but-not-really-a-wav" * 4])
def test_undecodable_audio_is_low_confidence(payload: bytes) -> None:
    transcript = WhisperASR("small.en").transcribe(payload)

    assert transcript.text == ""
    assert is_low_confidence(transcript)


def test_transcribe_aggregates_segment_confidence(fake_whisper: FakeWhisperFactory) -> None:
    transcript = WhisperASR("small.en").transcribe(_tone_wav(4.0))

    assert transcript.text == "Recommend a stainless cleaner."
    assert transcript.segments == [
        TranscriptSegment(start=0.0, end=1.0, text="Recommend a"),
        TranscriptSegment(start=1.0, end=4.0, text="stainless cleaner."),
    ]
    assert transcript.avg_logprob == pytest.approx((-0.2 * 1.0 - 0.6 * 3.0) / 4.0)
    assert transcript.no_speech_prob == pytest.approx((0.1 * 1.0 + 0.3 * 3.0) / 4.0)
    assert transcript.duration_s == pytest.approx(4.0)
    assert transcript.language == "en"
    assert not is_low_confidence(transcript)


def test_transcribe_uses_english_vad_and_domain_prompt(
    fake_whisper: FakeWhisperFactory, tmp_path: Path
) -> None:
    clip = tmp_path / "clip.wav"
    clip.write_bytes(_tone_wav(0.5))

    WhisperASR("small.en", device="cpu", compute_type="int8").transcribe(clip)

    assert fake_whisper.loads == [("small.en", "cpu", "int8")]
    options = fake_whisper.calls[0]
    assert options["samples"] == pytest.approx(ASR_SAMPLE_RATE / 2, abs=32)
    assert options["language"] == "en"
    assert options["vad_filter"] is True
    assert options["beam_size"] == 5
    assert options["word_timestamps"] is False
    assert options["initial_prompt"] == DOMAIN_PROMPT


def test_model_loads_lazily_and_once_across_threads(fake_whisper: FakeWhisperFactory) -> None:
    fake_whisper.load_delay_s = 0.05
    engine = WhisperASR("small.en")
    assert fake_whisper.loads == []

    clip = _tone_wav(0.5)
    with ThreadPoolExecutor(max_workers=8) as pool:
        transcripts = list(pool.map(lambda _: engine.transcribe(clip), range(8)))

    assert len(fake_whisper.loads) == 1
    assert {t.text for t in transcripts} == {"Recommend a stainless cleaner."}


def test_from_settings_uses_voice_settings(
    settings: Settings, fake_whisper: FakeWhisperFactory
) -> None:
    configured = settings.model_copy(
        update={"asr_model": "tiny.en", "asr_device": "auto", "asr_compute_type": "float32"}
    )

    WhisperASR.from_settings(configured).transcribe(_tone_wav(0.5))

    assert fake_whisper.loads == [("tiny.en", "auto", "float32")]


@pytest.mark.parametrize(
    "term", ["Clorox", "Mrs. Meyer's", "Bar Keepers Friend", "stainless steel"]
)
def test_domain_prompt_mentions_catalog_vocabulary(term: str) -> None:
    assert term in DOMAIN_PROMPT


@pytest.mark.slow
@pytest.mark.skipif(not SayTTS.is_available(), reason="needs macOS `say` and `afconvert`")
def test_whisper_transcribes_say_audio(tmp_path: Path) -> None:
    speech = SayTTS().synthesize(SPOKEN_REQUEST, tmp_path / "request.wav")

    transcript = WhisperASR("small.en").transcribe(Path(speech.path))

    text = transcript.text.lower()
    assert "stainless" in text
    assert "cleaner" in text
    assert not is_low_confidence(transcript)


def test_one_silent_pause_does_not_make_a_long_request_low_confidence(
    fake_whisper: FakeWhisperFactory,
) -> None:
    # ProofAgent voice run: 86-136 s requests transcribed word for word (log-prob -0.2) were
    # answered "Sorry, I didn't catch that" because one pause segment had no_speech 0.95.
    fake_whisper.segments = [
        FakeSegment(0.0, 40.0, " Our compliance team needs", avg_logprob=-0.2, no_speech_prob=0.02),
        FakeSegment(40.0, 42.0, " a", avg_logprob=-0.4, no_speech_prob=0.95),
        FakeSegment(
            42.0, 86.0, " natural cleaner under $10.", avg_logprob=-0.2, no_speech_prob=0.03
        ),
    ]

    transcript = WhisperASR("small.en").transcribe(_tone_wav(4.0))

    assert transcript.no_speech_prob < 0.1
    assert not is_low_confidence(transcript)
