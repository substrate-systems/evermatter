## Why

On CUDA, the speech model can stop before the end of a decoding window and ask for another read from its last timestamp. The engine's batched pipeline drops that request, so the rest of the window is lost and the transcript does not show it. The latest engine release and its main branch behave the same way.

## What Changes

- The speech stage reads the rest of each window that the model left open, in batches, within the declared number of reads.
- A window that the model closed is not read again. Asked about silence, the model writes stock phrases that nobody said.
- Speech that gives no sure text carries one mark in the transcript, `(part not transcribed)`, at its time.
- The sidecar records the number of marks in the transcript as `asr_unread_stretches`.

## Capabilities

### Modified Capabilities

- `automatic-media-processing`: the batched decode reads on where the model asks for it, and marks what gives no sure text.

## Impact

- Code: `extract.py`, `asr_facts.py`, `preserve.py`, `media_models.json`.
- A completed transcript keeps its text until a caller reprocesses it.
