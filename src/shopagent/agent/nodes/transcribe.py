"""``transcribe`` node: speech to text, with a confidence check (ASR-01 … ASR-05)."""

from __future__ import annotations

import logging

from shopagent.agent.deps import AgentDeps
from shopagent.agent.state import AgentState, Node
from shopagent.agent.trace import Step, traced
from shopagent.schemas import Transcript
from shopagent.voice.confidence import is_low_confidence

logger = logging.getLogger(__name__)

_SILENCE = Transcript(text="", no_speech_prob=1.0)


@traced(Node.TRANSCRIBE)
def transcribe_node(state: AgentState, deps: AgentDeps) -> Step:
    """Transcribe the turn's audio; failures yield an empty (low-confidence) transcript.

    Empty audio is not sent to the recognizer: it is silence, so the user is asked to
    repeat.
    """
    audio = state.get("audio_in")
    errors: list[str] = []
    if not audio:
        transcript = _SILENCE
        errors.append("transcribe: the recording is empty.")
    elif deps.asr is None:
        transcript = _SILENCE
        errors.append("transcribe: no speech recognizer is configured.")
    else:
        try:
            transcript = deps.asr.transcribe(audio)
        except Exception as exc:  # any decoder/model failure means "ask the user to repeat"
            logger.warning("ASR failed: %s", exc)
            transcript = _SILENCE
            errors.append(f"transcribe: the audio could not be transcribed ({exc}).")
    confidence = "low confidence" if is_low_confidence(transcript) else "ok"
    return Step(
        update={"transcript": transcript, "user_text": transcript.text.strip(), "errors": errors},
        summary=f'"{transcript.text.strip()}" ({transcript.duration_s:.1f} s, {confidence})',
        detail={
            "avg_logprob": transcript.avg_logprob,
            "no_speech_prob": transcript.no_speech_prob,
            "segments": len(transcript.segments),
        },
    )
