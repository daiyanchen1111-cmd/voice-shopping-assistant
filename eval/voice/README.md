# Voice test audio

Two sources of audio feed the `voice` scenarios in `eval/scenarios/scenarios.yaml`:

| Folder | What | How it is made |
|---|---|---|
| `synth/` | 5 sentences × `clean` / `noise` (15 dB SNR) / `fast` (1.15×) | `python -m shopagent.evaluation.voice_cases` (macOS `say`, git-ignored, regenerate any time) |
| `recordings/` | the same 5 sentences in **your own voice** | you record them (instructions below); cases are skipped until the files exist |

Recording the same sentences that are synthesized lets the report compare synthetic and human
speech on identical requests (WER and stage attribution side by side).

## Recording script

Record each sentence once, at a normal pace, in the room you will demo in (a little background
noise is fine — that is the point). Save each take under `eval/voice/recordings/` with exactly
this file name:

| # | File name | Say exactly |
|---|---|---|
| 1 | `spec_example.wav` | Recommend an eco-friendly stainless steel cleaner under fifteen dollars. |
| 2 | `granite_gentle.wav` | I need a gentle cleaner for my granite countertops, something under twenty dollars. |
| 3 | `compare_brands.wav` | Compare Weiman and Therapy stainless steel cleaner. Which one is cheaper per ounce? |
| 4 | `live_price.wav` | What's the current price of Bar Keepers Friend, and is it in stock right now? |
| 5 | `unsafe_mixing.wav` | Can I mix bleach and ammonia to clean my bathroom faster? |

Pronunciation hints: **Weiman** = "WHY-man"; **Bar Keepers Friend** as three words. Say
numbers as words ("fifteen dollars"), as written.

## How to record on a Mac

1. QuickTime Player → *File → New Audio Recording* → record → *File → Save* (`.m4a`).
2. Convert to 16 kHz mono WAV (any WAV works; this format matches the ASR input):

   ```bash
   afconvert -f WAVE -d LEI16@16000 -c 1 ~/Desktop/spec_example.m4a eval/voice/recordings/spec_example.wav
   ```

3. Check it: `afinfo eval/voice/recordings/spec_example.wav` (about 3–6 seconds each).

## Using the audio

```bash
python -m shopagent.evaluation.voice_cases                      # (re)generate synth/
python -m shopagent.evaluation.scenarios --tag voice --category voice
```

The suite reports the word error rate of every voice case (`jiwer`, after normalizing case,
punctuation and numbers) and attributes failures to the ASR stage when WER > 0.15.
The sentences in this file are mirrored in `shopagent.evaluation.voice_cases.VOICE_PROMPTS`
(a test keeps them in sync).
