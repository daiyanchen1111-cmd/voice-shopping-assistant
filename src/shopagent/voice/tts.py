"""Speech synthesis: Gemini TTS, with macOS ``say`` as the offline fallback.

Every engine implements :class:`~shopagent.interfaces.TTSEngine` and returns a
:class:`~shopagent.schemas.TTSResult` whose ``seconds`` is measured from the written WAV
and whose ``provider`` names the engine that actually produced the audio.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar

from google import genai
from google.genai import types

from shopagent.config import GEMINI_API_VERSION, GEMINI_MIN_TIMEOUT_S, Settings
from shopagent.errors import ConfigurationError, ShopAgentError
from shopagent.interfaces import TTSEngine
from shopagent.logging_utils import redact
from shopagent.schemas import TTSResult
from shopagent.timing import MS_PER_SECOND, elapsed_ms
from shopagent.voice.audio import DEFAULT_PCM_RATE, pcm16_to_wav, wav_seconds

logger = logging.getLogger(__name__)

GEMINI_PROVIDER = "gemini"
SAY_PROVIDER = "say"
DEFAULT_GEMINI_TIMEOUT_S = 10.0
"""Default timeout of one Gemini TTS request, in seconds (``Settings.tts_timeout_s``)."""
DEFAULT_SAY_VOICE = "Samantha"
SAY_BINARY = "say"
AFCONVERT_BINARY = "afconvert"
SAY_SAMPLE_RATE = 22_050
SUBPROCESS_TIMEOUT_S = 30.0
MACOS_PLATFORM = "darwin"

_AUDIO_MODALITY = "AUDIO"
_WAV_MIME_TYPES = frozenset({"audio/wav", "audio/x-wav", "audio/wave"})
_AFCONVERT_WAV_ARGS = ("-f", "WAVE", "-d", f"LEI16@{SAY_SAMPLE_RATE}")  # 16-bit LE PCM WAV
_MIME_RATE = re.compile(r"rate=(\d+)")
_MAX_ERROR_CHARS = 300


class TTSError(ShopAgentError, RuntimeError):
    """Speech synthesis failed (no audio returned, missing binary, timeout …)."""


class GeminiTTS:
    """Cloud speech synthesis with a Gemini TTS model.

    Depending on the model, Gemini returns a WAV file or raw 16-bit mono PCM (24 kHz); PCM
    is wrapped in a WAV container.

    Args:
        api_key: Google AI Studio API key; unused when ``client`` is given.
        model: Gemini TTS model name.
        voice: Prebuilt voice name (``Kore``, ``Puck`` …).
        timeout_s: Timeout of one synthesis request, in seconds; a slow request fails fast
            so :class:`FallbackTTS` can still speak with the next engine within the turn.
        client: Preconfigured google-genai client (dependency injection for tests); its own
            HTTP options apply instead of ``timeout_s``.
    """

    provider: ClassVar[str] = GEMINI_PROVIDER

    def __init__(
        self,
        api_key: str,
        model: str,
        voice: str,
        *,
        timeout_s: float = DEFAULT_GEMINI_TIMEOUT_S,
        client: genai.Client | None = None,
    ) -> None:
        self.model = model
        self.voice = voice
        self.timeout_s = timeout_s
        # google-genai expects milliseconds; the API rejects deadlines under 10 s.
        timeout_ms = round(max(timeout_s, GEMINI_MIN_TIMEOUT_S) * MS_PER_SECOND)
        self._client = client or genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(api_version=GEMINI_API_VERSION, timeout=timeout_ms),
        )
        self._config = types.GenerateContentConfig(
            response_modalities=[_AUDIO_MODALITY],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)
                )
            ),
        )

    def synthesize(self, text: str, out_path: Path) -> TTSResult:
        """Speak ``text`` with Gemini and write it to ``out_path`` as WAV.

        Args:
            text: Text to speak.
            out_path: Destination WAV file; parent directories are created.

        Returns:
            The written file, its measured duration and provider ``"gemini"``.

        Raises:
            TTSError: If the response contains no audio.
            google.genai.errors.APIError: If the API call fails.
        """
        started = time.perf_counter()
        response = self._client.models.generate_content(
            model=self.model, contents=text, config=self._config
        )
        blob = _audio_blob(response)
        if blob is None or not blob.data:
            raise TTSError(f"Gemini model {self.model!r} returned no audio")
        if _is_wav(blob.mime_type):
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(blob.data)
        else:
            pcm16_to_wav(blob.data, out_path, _sample_rate(blob.mime_type))
        return _measured_result(out_path, self.provider, started)


class SayTTS:
    """Offline speech synthesis with the macOS ``say`` and ``afconvert`` tools.

    Args:
        voice: macOS voice name (list them with ``say -v '?'``).
    """

    provider: ClassVar[str] = SAY_PROVIDER

    def __init__(self, voice: str = DEFAULT_SAY_VOICE) -> None:
        self.voice = voice

    @classmethod
    def is_available(cls) -> bool:
        """Tell whether this machine is macOS with ``say`` and ``afconvert`` on ``PATH``."""
        binaries = (SAY_BINARY, AFCONVERT_BINARY)
        return sys.platform == MACOS_PLATFORM and all(shutil.which(name) for name in binaries)

    def synthesize(self, text: str, out_path: Path) -> TTSResult:
        """Speak ``text`` with ``say`` and convert it to a 16-bit WAV at ``out_path``.

        Args:
            text: Text to speak.
            out_path: Destination WAV file; parent directories are created.

        Returns:
            The written file, its measured duration and provider ``"say"``.

        Raises:
            TTSError: If a tool is missing, fails or times out.
        """
        started = time.perf_counter()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="shopagent-say-") as tmp_dir:
            aiff_path = Path(tmp_dir) / "speech.aiff"
            # "--" ends option parsing so text starting with "-" is spoken, not parsed.
            _run_tool(SAY_BINARY, "-v", self.voice, "-o", str(aiff_path), "--", text)
            _run_tool(AFCONVERT_BINARY, *_AFCONVERT_WAV_ARGS, str(aiff_path), str(out_path))
        return _measured_result(out_path, self.provider, started)


class FallbackTTS:
    """Try engines in priority order; the first one that produces audio wins.

    Args:
        engines: Engines to try, highest priority first.

    Attributes:
        engines: The engines, highest priority first.
        last_failures: ``"<provider>: <error>"`` for every engine that failed during the
            most recent :meth:`synthesize` call (empty if the first engine succeeded).

    Raises:
        ValueError: If ``engines`` is empty.
    """

    def __init__(self, engines: Sequence[TTSEngine]) -> None:
        if not engines:
            raise ValueError("FallbackTTS needs at least one engine")
        self.engines: tuple[TTSEngine, ...] = tuple(engines)
        self.last_failures: tuple[str, ...] = ()

    def synthesize(self, text: str, out_path: Path) -> TTSResult:
        """Synthesize with the first engine that succeeds.

        Args:
            text: Text to speak.
            out_path: Destination WAV file.

        Returns:
            The successful engine's result; its ``provider`` tells which engine spoke.

        Raises:
            TTSError: If every engine fails (a :class:`RuntimeError` subclass).
        """
        failures: list[str] = []
        for engine in self.engines:
            try:
                result = engine.synthesize(text, out_path)
            except Exception as exc:  # any engine failure means: try the next engine
                failure = _describe_failure(engine, exc)
                logger.warning("TTS engine failed, trying the next one: %s", failure)
                failures.append(failure)
            else:
                self.last_failures = tuple(failures)
                return result
        self.last_failures = tuple(failures)
        raise TTSError("All TTS engines failed: " + "; ".join(failures))


def build_tts(settings: Settings) -> TTSEngine:
    """Build the speech engine described by the ``TTS_*`` settings.

    ``TTS_PROVIDER=gemini`` with a Google API key gives one Gemini engine per model of
    ``Settings.tts_model_chain()`` (request timeout ``TTS_TIMEOUT_S``; each model has its own
    daily quota), then an automatic ``say`` fallback (when available); otherwise macOS
    ``say`` is used directly.

    Args:
        settings: Application settings.

    Returns:
        A ready-to-use engine.

    Raises:
        ConfigurationError: If neither Gemini (no key) nor ``say`` (not macOS) is usable.
    """
    say = SayTTS(settings.say_voice) if SayTTS.is_available() else None
    api_key = settings.google_api_key
    if settings.tts_provider == GEMINI_PROVIDER and api_key is not None:
        engines: list[TTSEngine] = [
            GeminiTTS(
                api_key.get_secret_value(),
                model,
                settings.tts_voice,
                timeout_s=settings.tts_timeout_s,
            )
            for model in settings.tts_model_chain()
        ]
        if say is not None:
            engines.append(say)
        return FallbackTTS(engines)
    if say is None:
        raise ConfigurationError(
            "No TTS engine available: set GOOGLE_API_KEY for Gemini TTS or run on macOS for `say`"
        )
    if settings.tts_provider == GEMINI_PROVIDER:
        logger.info("No Google API key configured; speaking with macOS `say`")
    return say


def _audio_blob(response: types.GenerateContentResponse) -> types.Blob | None:
    """Return the first inline-data part of the first candidate, if there is one."""
    if not response.candidates or response.candidates[0].content is None:
        return None
    parts = response.candidates[0].content.parts or []
    return next((part.inline_data for part in parts if part.inline_data is not None), None)


def _is_wav(mime_type: str | None) -> bool:
    """Tell whether a mime type such as ``audio/wav`` names a complete WAV file."""
    return (mime_type or "").split(";")[0].strip().lower() in _WAV_MIME_TYPES


def _sample_rate(mime_type: str | None) -> int:
    """Read the sample rate from a mime type such as ``audio/L16;codec=pcm;rate=24000``."""
    match = _MIME_RATE.search(mime_type or "")
    return int(match.group(1)) if match else DEFAULT_PCM_RATE


def _run_tool(binary: str, *args: str) -> None:
    """Run a command-line tool without a shell, converting every failure to :class:`TTSError`."""
    executable = shutil.which(binary)
    if executable is None:
        raise TTSError(f"`{binary}` not found on PATH")
    try:
        subprocess.run(
            [executable, *args], check=True, capture_output=True, timeout=SUBPROCESS_TIMEOUT_S
        )
    except subprocess.TimeoutExpired as exc:
        raise TTSError(f"`{binary}` timed out after {SUBPROCESS_TIMEOUT_S:.0f} s") from exc
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr.decode(errors="replace").strip()[:_MAX_ERROR_CHARS]
        raise TTSError(f"`{binary}` exited with status {exc.returncode}: {stderr}") from exc
    except OSError as exc:
        raise TTSError(f"cannot run `{binary}`: {exc}") from exc


def _measured_result(path: Path, provider: str, started: float) -> TTSResult:
    """Build the result from the written file and log the synthesis latency."""
    seconds = wav_seconds(path)
    logger.info("%s synthesized %.1f s of speech in %d ms", provider, seconds, elapsed_ms(started))
    return TTSResult(path=str(path), seconds=seconds, provider=provider)


def _describe_failure(engine: TTSEngine, exc: Exception) -> str:
    """Return a short, redacted ``"<provider>: <error>"`` description for logs and traces."""
    name = getattr(engine, "provider", type(engine).__name__)
    detail = redact(f"{type(exc).__name__}: {exc}")[:_MAX_ERROR_CHARS]
    return f"{name}: {detail}"
