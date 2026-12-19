## Why

On CUDA, the speech model can stop before the end of a decoding window and expect the next read to resume at its last timestamp. The engine's batched pipeline never resumes, so the rest of the window is lost and the transcript does not show it. The latest engine release and its main branch behave the same way.

## What Changes

- The speech stage reads the unread end of each window again, in batches, until nothing is left or the declared number of passes is reached.
- Speech that still gives no text carries one mark in the transcript, `(part not transcribed)`, at its time.
- The sidecar records the number of marked stretches as `asr_unread_stretches`.

## Capabilities

### Modified Capabilities

- `automatic-media-processing`: the batched decode reads all detected speech, and marks what gives no text.

## Impact

- Code: `extract.py`, `asr_facts.py`, `preserve.py`, `media_models.json`.
- A completed transcript keeps its text until a caller reprocesses it.
