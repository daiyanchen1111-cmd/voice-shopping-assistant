from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from shopagent.voice.audio import (
    ASR_SAMPLE_RATE,
    AudioDecodeError,
    decode_to_16k_mono,
    pcm16_to_wav,
    wav_seconds,
    write_wav,
)

SOURCE_RATE = 44_100
TONE_HZ = 440.0


def _stereo_tone(seconds: float, rate: int = SOURCE_RATE) -> np.ndarray:
    t = np.arange(int(seconds * rate)) / rate
    mono = 0.3 * np.sin(2 * np.pi * TONE_HZ * t)
    return np.column_stack([mono, mono]).astype(np.float32)


def test_wav_seconds(tmp_path: Path) -> None:
    path = tmp_path / "half_second.wav"
    write_wav(path, np.zeros(ASR_SAMPLE_RATE // 2, dtype=np.float32), ASR_SAMPLE_RATE)

    assert wav_seconds(path) == pytest.approx(0.5)


def test_write_wav_writes_16_bit_pcm_and_creates_parents(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "dir" / "tone.wav"

    write_wav(path, np.zeros(100, dtype=np.float32), 22_050)

    info = sf.info(str(path))
    assert (info.samplerate, info.channels, info.subtype) == (22_050, 1, "PCM_16")


def test_write_wav_clips_out_of_range_floats(tmp_path: Path) -> None:
    path = tmp_path / "loud.wav"

    write_wav(path, np.array([2.0, -2.0, 0.5], dtype=np.float32), ASR_SAMPLE_RATE)

    samples, _ = sf.read(str(path), dtype="float32")
    np.testing.assert_allclose(samples, [1.0, -1.0, 0.5], atol=1e-4)


def test_pcm16_to_wav_round_trips_samples(tmp_path: Path) -> None:
    rate = 24_000
    original = (np.arange(rate // 4) % 2000 - 1000).astype("<i2")
    path = tmp_path / "gemini.wav"

    pcm16_to_wav(original.tobytes(), path, rate)

    restored, restored_rate = sf.read(str(path), dtype="int16")
    assert restored_rate == rate
    assert wav_seconds(path) == pytest.approx(0.25)
    np.testing.assert_array_equal(restored, original)


def test_pcm16_to_wav_rejects_odd_byte_count(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="16-bit"):
        pcm16_to_wav(b"\x00\x01\x02", tmp_path / "broken.wav")


def test_decode_resamples_stereo_file_to_16k_mono(tmp_path: Path) -> None:
    path = tmp_path / "stereo_44k.wav"
    sf.write(str(path), _stereo_tone(1.0), SOURCE_RATE, subtype="PCM_16")

    samples = decode_to_16k_mono(path)

    assert samples.dtype == np.float32
    assert samples.ndim == 1
    assert samples.size == pytest.approx(ASR_SAMPLE_RATE, abs=32)
    assert float(np.max(np.abs(samples))) > 0.25  # the tone survives the downmix


def test_decode_accepts_bytes_and_path_identically(tmp_path: Path) -> None:
    path = tmp_path / "tone.wav"
    sf.write(str(path), _stereo_tone(0.5), SOURCE_RATE, subtype="PCM_16")

    from_path = decode_to_16k_mono(path)
    from_bytes = decode_to_16k_mono(path.read_bytes())

    np.testing.assert_array_equal(from_path, from_bytes)


@pytest.mark.parametrize("payload", [b"", b"definitely not an audio container" * 8])
def test_decode_rejects_undecodable_bytes(payload: bytes) -> None:
    with pytest.raises(AudioDecodeError):
        decode_to_16k_mono(payload)


def test_decode_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(AudioDecodeError):
        decode_to_16k_mono(tmp_path / "missing.wav")
