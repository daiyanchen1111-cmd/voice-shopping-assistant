"""Transcript confidence check shared by the recognizer and the agent's ``transcribe`` node.

Kept apart from :mod:`shopagent.voice.asr` so the agent can judge a transcript without
importing faster-whisper.
"""

from __future__ import annotations

from typing import Final

from shopagent.schemas import Transcript

MIN_AVG_LOGPROB: Final = -1.0
"""Transcripts whose mean token log-probability is below this are low confidence."""
MAX_NO_SPEECH_PROB: Final = 0.6
"""A no-speech probability above this means silence or noise, if decoding was also unsure."""
NO_SPEECH_MIN_LOGPROB: Final = -0.5
"""Decoding at or above this log-probability is speech, whatever the no-speech probability.

Whisper itself treats a segment as silence only when both signals agree (its defaults:
no-speech > 0.6 *and* log-prob < -1.0). The no-speech probability alone is unreliable: the
macOS ``say`` voice scores 0.7-0.9 on word-perfect transcripts. -0.5 (stricter than
Whisper's -1.0) still rejects the low-certainty text Whisper invents on noise.
"""


def is_low_confidence(transcript: Transcript) -> bool:
    """Tell whether a transcript is too unreliable to act on.

    Args:
        transcript: ASR output.

    Returns:
        ``True`` if the text is empty, the mean log-probability is below
        :data:`MIN_AVG_LOGPROB`, or the no-speech probability exceeds
        :data:`MAX_NO_SPEECH_PROB` while the log-probability is below
        :data:`NO_SPEECH_MIN_LOGPROB`.
    """
    likely_no_speech = (
        transcript.no_speech_prob > MAX_NO_SPEECH_PROB
        and transcript.avg_logprob < NO_SPEECH_MIN_LOGPROB
    )
    return (
        not transcript.text.strip() or transcript.avg_logprob < MIN_AVG_LOGPROB or likely_no_speech
    )
