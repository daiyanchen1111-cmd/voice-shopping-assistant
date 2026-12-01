"""Speech recognition with faster-whisper, tuned for spoken shopping requests.

The recognizer runs locally (CTranslate2), so it keeps working in offline degraded mode.
Silent or undecodable input never raises: it yields an empty transcript, which
:func:`shopagent.voice.confidence.is_low_confidence` flags so the agent can ask the user to
repeat.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from statistics import fmean
from typing import Protocol, Self

import numpy as np
from faster_whisper import WhisperModel

from shopagent.config import Settings
from shopagent.schemas import Transcript, TranscriptSegment
from shopagent.timing import elapsed_ms
from shopagent.voice.audio import ASR_SAMPLE_RATE, AudioDecodeError, FloatAudio, decode_to_16k_mono

logger = logging.getLogger(__name__)

LANGUAGE = "en"
BEAM_SIZE = 5
SILENCE_PEAK_AMPLITUDE = 1e-3
"""Peak amplitude (−60 dBFS) below which audio is treated as silence without running ASR."""
NO_SPEECH_PROB_SILENCE = 1.0
"""``no_speech_prob`` reported when no speech at all was found."""

DOMAIN_PROMPT = (
    "Shopping for household cleaning products from Clorox, Lysol, Method, Mrs. Meyer's, "
    "Seventh Generation, Weiman, Bar Keepers Friend, Therapy, Puracy, ECOS, Bona, Pledge, "
    "Windex, Simple Green, Scrubbing Bubbles, Zep and Granite Gold: a stainless steel, "
    "granite, quartz or hardwood floor cleaner, polish or degreaser that is eco-friendly, "
    "plant-based, non-toxic, biodegradable or fragrance-free."
)
"""Whisper ``initial_prompt`` that primes the decoder with catalog brands and vocabulary."""


class _Segment(Protocol):
    """The fields of a faster-whisper segment that the transcript is built from."""

    @property
    def start(self) -> float: ...
    @property
    def end(self) -> float: ...
    @property
    def text(self) -> str: ...
    @property
    def avg_logprob(self) -> float: ...
    @property
    def no_speech_prob(self) -> float: ...


class WhisperASR:
    """Local faster-whisper recognizer implementing :class:`~shopagent.interfaces.ASREngine`.

    The model is loaded lazily, exactly once, on the first non-silent request and is then
    shared by every thread (faster-whisper models are safe to call concurrently).

    Args:
        model_size: faster-whisper model name (``small.en``) or local model directory.
        device: CTranslate2 device (``cpu``, ``cuda``, ``mps`` or ``auto``).
        compute_type: CTranslate2 quantization (``int8``, ``float16`` …).
        initial_prompt: Decoder priming text; ``None`` disables priming.
    """

    def __init__(
        self,
        model_size: str,
        device: str = "cpu",
        compute_type: str = "int8",
        initial_prompt: str | None = DOMAIN_PROMPT,
    ) -> None:
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.initial_prompt = initial_prompt
        self._model: WhisperModel | None = None
        self._load_lock = threading.Lock()

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        """Create a recognizer configured by the ``ASR_*`` settings.

        Args:
            settings: Application settings (``asr_model``, ``asr_device``,
                ``asr_compute_type``).

        Returns:
            A recognizer whose model is not loaded yet.
        """
        return cls(
            settings.asr_model,
            device=settings.asr_device,
            compute_type=settings.asr_compute_type,
        )

    def transcribe(self, audio: bytes | Path) -> Transcript:
        """Transcribe English speech.

        Args:
            audio: Encoded audio bytes (WAV, MP3 …) or the path of an audio file.

        Returns:
            The transcript with segment timestamps and confidence statistics. Silent,
            empty or undecodable audio yields an empty-text transcript instead of raising.
        """
        try:
            samples = decode_to_16k_mono(audio)
        except AudioDecodeError as exc:
            logger.warning("Treating undecodable audio as silence: %s", exc)
            return _empty_transcript(duration_s=0.0)
        duration_s = samples.size / ASR_SAMPLE_RATE
        if _is_silent(samples):
            logger.info("Skipping ASR for %.1f s of silent audio", duration_s)
            return _empty_transcript(duration_s)
        return self._recognize(samples, duration_s)

    def _recognize(self, samples: FloatAudio, duration_s: float) -> Transcript:
        model = self._get_model()
        started = time.perf_counter()
        segments, info = model.transcribe(
            samples,
            language=LANGUAGE,
            beam_size=BEAM_SIZE,
            vad_filter=True,
            word_timestamps=False,
            initial_prompt=self.initial_prompt,
        )
        decoded: list[_Segment] = list(segments)  # decoding runs while the generator is consumed
        logger.info(
            "Transcribed %.1f s of audio into %d segment(s) in %d ms",
            duration_s,
            len(decoded),
            elapsed_ms(started),
        )
        return _build_transcript(decoded, language=info.language, duration_s=duration_s)

    def _get_model(self) -> WhisperModel:
        if self._model is None:
            with self._load_lock:
                if self._model is None:
                    self._model = self._load_model()
        return self._model

    def _load_model(self) -> WhisperModel:
        started = time.perf_counter()
        model = WhisperModel(self.model_size, device=self.device, compute_type=self.compute_type)
        logger.info(
            "Loaded faster-whisper %r (device=%s, compute_type=%s) in %d ms",
            self.model_size,
            self.device,
            self.compute_type,
            elapsed_ms(started),
        )
        return model


def _build_transcript(
    segments: Sequence[_Segment], *, language: str, duration_s: float
) -> Transcript:
    """Join segments into a transcript with duration-weighted confidence statistics."""
    spoken = [segment for segment in segments if segment.text.strip()]
    if not spoken:
        return _empty_transcript(duration_s, language)
    return Transcript(
        text=" ".join(segment.text.strip() for segment in spoken),
        segments=[
            TranscriptSegment(start=segment.start, end=segment.end, text=segment.text.strip())
            for segment in spoken
        ],
        language=language,
        avg_logprob=_duration_weighted(spoken, lambda segment: segment.avg_logprob),
        # A mean, not the maximum: one pause in a long request must not void the transcript.
        no_speech_prob=_duration_weighted(spoken, lambda segment: segment.no_speech_prob),
        duration_s=duration_s,
    )


def _duration_weighted(segments: Sequence[_Segment], value: Callable[[_Segment], float]) -> float:
    """Mean of a per-segment statistic weighted by duration (plain mean if all are instant)."""
    weights = [max(segment.end - segment.start, 0.0) for segment in segments]
    return fmean(
        [value(segment) for segment in segments], weights=weights if any(weights) else None
    )


def _empty_transcript(duration_s: float, language: str = LANGUAGE) -> Transcript:
    return Transcript(
        text="", language=language, no_speech_prob=NO_SPEECH_PROB_SILENCE, duration_s=duration_s
    )


def _is_silent(samples: FloatAudio) -> bool:
    return samples.size == 0 or float(np.max(np.abs(samples))) < SILENCE_PEAK_AMPLITUDE
