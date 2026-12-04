# Match standalone transcripts to recordings

## Why

A person may already have the transcript of a recording as a separate file. Today Evermatter keeps the two apart, and transcribes the recording again, less well and at a cost.

## What Changes

- When a recording is about to be transcribed, Evermatter compares two short samples of its speech with the transcripts in the vault. If both samples fit the same transcript, the recording links to it.
- When that transcript has times that fit the whole recording, the recording uses its text and is not transcribed.
- When the transcript arrives after the recording was transcribed, or has no times, Evermatter links the two and keeps the recording's own text.

Nobody has to confirm a match. The recording's page shows the linked transcript, when Evermatter matched it by itself, and whether the text came from it. One step undoes a match: when a person removes the link, the recording gets its own transcription and the link does not return.

## Capabilities

### New Capabilities

- `standalone-media-transcripts` covers the link between a recording and a transcript that arrived as its own file, and the use of that transcript's text.

### Modified Capabilities

None. The recording keeps its existing extraction, and the link is an ordinary page relation.

## Impact

This change adds one relation and its page field, one step in the media worker before speech recognition, and one ledger stage after text is published. Reading SubRip and WebVTT files ships separately and needs no change to a contract.
