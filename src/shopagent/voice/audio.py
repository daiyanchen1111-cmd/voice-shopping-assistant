"""Audio helpers shared by speech recognition and speech synthesis.

Decoding goes through PyAV, which bundles FFmpeg, so WAV, MP3, AIFF, FLAC, OGG and WebM
inputs work without a system FFmpeg. Every file written here is 16-bit PCM WAV.
"""

from __future__ import annotations

import io
import logging
import wave
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import av
import numpy as np
import numpy.typing as npt
import soundfile as sf
from av.audio.frame import AudioFrame
from av.audio.resampler import AudioResampler
from av.container import InputContainer

from shopagent.errors import ShopAgentError

logger = logging.getLogger(__name__)

ASR_SAMPLE_RATE = 16_000
"""Sample rate (Hz) expected by Whisper models."""
DEFAULT_PCM_RATE = 24_000
"""Sample rate (Hz) of the raw PCM returned by Gemini TTS."""
PCM16_SAMPLE_WIDTH = 2
"""Bytes per sample of 16-bit PCM."""
MONO_CHANNELS = 1

_DECODED_FORMAT = "flt"  # packed float32, already scaled to [-1, 1]
_DECODED_LAYOUT = "mono"
_WAV_FORMAT = "WAV"
_WAV_SUBTYPE = "PCM_16"
_FULL_SCALE = 1.0

FloatAudio = npt.NDArray[np.float32]


class AudioDecodeError(ShopAgentError, ValueError):
    """The input is missing, empty, corrupt or not in a supported audio format."""


def decode_to_16k_mono(audio: bytes | Path) -> FloatAudio:
    """Decode audio in any container to mono float32 samples at 16 kHz.

    Args:
        audio: Encoded audio (WAV, MP3, AIFF, WebM …) as bytes, or the path of an audio file.

    Returns:
        A 1-D float32 array in ``[-1, 1]`` sampled at :data:`ASR_SAMPLE_RATE`.

    Raises:
        AudioDecodeError: If the input cannot be opened or contains no audio stream.
    """
    source = io.BytesIO(audio) if isinstance(audio, bytes) else str(audio)
    try:
        with av.open(source, mode="r") as container:
            if not container.streams.audio:
                raise AudioDecodeError("the input contains no audio stream")
            chunks = [frame.to_ndarray().reshape(-1) for frame in _resampled_frames(container)]
    except (av.FFmpegError, OSError) as exc:
        raise AudioDecodeError(f"cannot decode audio: {exc}") from exc
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32, copy=False)


def wav_seconds(path: Path) -> float:
    """Return the duration of an audio file in seconds.

    Args:
        path: A WAV (or any libsndfile-readable) file.

    Returns:
        The number of frames divided by the sample rate.
    """
    info = sf.info(str(path))
    return float(info.frames / info.samplerate)


def write_wav(path: Path, samples: npt.NDArray[Any], rate: int) -> None:
    """Write samples to a 16-bit PCM WAV file, creating parent directories.

    Args:
        path: Destination file; overwritten if it exists.
        samples: ``(frames,)`` or ``(frames, channels)`` array. Floating-point samples are
            expected in ``[-1, 1]`` and clipped to that range; integer samples are written
            as-is.
        rate: Sample rate in Hz.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if np.issubdtype(samples.dtype, np.floating):
        samples = np.clip(samples, -_FULL_SCALE, _FULL_SCALE)
    sf.write(str(path), samples, rate, format=_WAV_FORMAT, subtype=_WAV_SUBTYPE)


def pcm16_to_wav(pcm: bytes, path: Path, rate: int = DEFAULT_PCM_RATE) -> None:
    """Wrap raw little-endian 16-bit mono PCM (Gemini TTS output) in a WAV container.

    Args:
        pcm: Raw sample bytes, two per sample.
        path: Destination file; parent directories are created.
        rate: Sample rate of ``pcm`` in Hz.

    Raises:
        ValueError: If ``pcm`` does not contain a whole number of 16-bit samples.
    """
    if len(pcm) % PCM16_SAMPLE_WIDTH:
        raise ValueError(f"PCM payload of {len(pcm)} bytes is not whole 16-bit samples")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(MONO_CHANNELS)
        wav.setsampwidth(PCM16_SAMPLE_WIDTH)
        wav.setframerate(rate)
        wav.writeframes(pcm)


def _resampled_frames(container: InputContainer) -> Iterator[AudioFrame]:
    """Yield the first audio stream as mono float32 frames at :data:`ASR_SAMPLE_RATE`."""
    resampler = AudioResampler(format=_DECODED_FORMAT, layout=_DECODED_LAYOUT, rate=ASR_SAMPLE_RATE)
    for frame in _decoded_frames(container):
        yield from resampler.resample(frame)
    yield from resampler.resample(None)  # flush the resampler's internal buffer


def _decoded_frames(container: InputContainer) -> Iterator[AudioFrame]:
    """Yield decoded frames of the first audio stream, skipping corrupt packets."""
    stream = container.streams.audio[0]
    for packet in container.demux(stream):
        try:
            yield from packet.decode()
        except av.error.InvalidDataError:
            logger.debug("Skipping a corrupt audio packet at pts=%s", packet.pts)
