"""Synthetic voice cases: WAV I/O, noise at a target SNR, speed-up, `say` synthesis."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from shopagent.evaluation.voice_cases import (
    SAMPLE_RATE,
    VOICE_PROMPTS,
    VoicePrompt,
    add_noise,
    change_speed,
    read_wav,
    say_to_wav,
    synth_filename,
    synthesize_cases,
    write_wav,
)

ONE_SECOND = SAMPLE_RATE
TONE_HZ = 440.0


def tone(seconds: float = 1.0) -> np.ndarray:
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    return (0.3 * np.sin(2 * np.pi * TONE_HZ * t)).astype(np.float32)


def fake_synthesizer(text: str, out_path: Path) -> None:
    write_wav(out_path, tone(1.0))


def test_voice_prompts_are_the_five_recording_sentences() -> None:
    assert len(VOICE_PROMPTS) == 5
    assert len({p.slug for p in VOICE_PROMPTS}) == 5
    readme = (Path(__file__).parents[2] / "eval" / "voice" / "README.md").read_text("utf-8")
    for prompt in VOICE_PROMPTS:
        assert prompt.text in readme


def test_wav_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "tone.wav"
    write_wav(path, tone())
    samples, rate = read_wav(path)
    assert rate == SAMPLE_RATE
    assert samples.shape == (ONE_SECOND,)
    assert np.allclose(samples, tone(), atol=1e-3)


def test_add_noise_hits_target_snr() -> None:
    clean = tone()
    noisy = add_noise(clean, snr_db=15.0, rng=np.random.default_rng(0))
    noise = noisy - clean
    snr = 10 * np.log10(np.mean(clean**2) / np.mean(noise**2))
    assert snr == pytest.approx(15.0, abs=0.5)
    assert np.max(np.abs(noisy)) <= 1.0


def test_change_speed_shortens_audio() -> None:
    fast = change_speed(tone(), factor=1.15)
    assert len(fast) == pytest.approx(ONE_SECOND / 1.15, abs=1)


def test_synthesize_cases_writes_every_perturbation(tmp_path: Path) -> None:
    prompt = VoicePrompt(slug="spec", text="Recommend a cleaner.")
    paths = synthesize_cases([prompt], tmp_path, synthesizer=fake_synthesizer)
    assert [p.name for p in paths] == [
        synth_filename("spec", "clean"),
        synth_filename("spec", "noise"),
        synth_filename("spec", "fast"),
    ]
    clean, _ = read_wav(paths[0])
    noisy, _ = read_wav(paths[1])
    fast, _ = read_wav(paths[2])
    assert len(noisy) == len(clean)
    assert not np.allclose(noisy, clean)
    assert len(fast) < len(clean)


def test_synthesize_rejects_unknown_perturbation(tmp_path: Path) -> None:
    unknown: tuple[Any, ...] = ("echo",)
    with pytest.raises(ValueError, match="echo"):
        synthesize_cases(VOICE_PROMPTS[:1], tmp_path, perturb=unknown, synthesizer=fake_synthesizer)


@pytest.mark.skipif(
    sys.platform != "darwin" or shutil.which("say") is None, reason="needs macOS `say`"
)
def test_say_to_wav_writes_16k_mono(tmp_path: Path) -> None:
    out = tmp_path / "say.wav"
    say_to_wav("Hello there.", out)
    samples, rate = read_wav(out)
    assert rate == SAMPLE_RATE
    assert len(samples) > SAMPLE_RATE // 4
