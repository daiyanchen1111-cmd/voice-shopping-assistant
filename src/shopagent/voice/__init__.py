"""Voice I/O: audio decoding, speech recognition (faster-whisper) and speech synthesis.

Submodules are imported explicitly (``shopagent.voice.asr``, ``shopagent.voice.tts``) so that
importing the package does not pull in the speech models' heavy dependencies.
"""
