## Why

A person records a meeting, a class or a dictation and wants to know who said what, and to read names spelled right. Four things fall short today:

1. Speakers are found only when the operator sets `EVERMATTER_DIARIZE`. Most recordings come out as one undivided transcript, and the owner's own lines are not linked to the owner.
2. An unknown voice is `Speaker A` in every recording. Nothing notices that the same unknown person spoke in five recordings, and nothing asks the person to name them once.
3. A voice profile is a free-text name. It is not linked to a person page, and a search by speaker returns whole pages, not the lines that the person said.
4. Proper nouns that the speech model does not know come out misspelled (a brand name becomes a near-homophone). An agent then reads the wrong word and can save a wrong conclusion.

A fifth problem is the wait for an evicted recording. The first read after a service restart answers `MEDIA_RESTORING` with the estimate `unknown`, because the throughput of earlier restores lives only in process memory.

Three defects in the speech stage were deferred to this batch: a real CUDA out-of-memory error leaves the device unusable, so the sequential fallback in the same process crashes; a word cut by a window boundary can be stored twice; and a token check fails every GPU transcription if a later faster-whisper 1.x changes its tokens.

## What Changes

- Speaker diarisation runs by default on every recording wherever the diarisation sidecar is installed. `EVERMATTER_DIARIZE=off` and a request's `diarize: false` still turn it off. Matching to enrolled profiles, the owner's included, runs without asking.
- Each unmatched voice is kept as a local voice print, outside the vault's pages. When the same unknown voice is heard in a number of recordings that the policy data sets, one review item asks the person to name it, with sample lines from each recording. Naming it enrols a profile and relabels those recordings. Dismissing it deletes its prints.
- A voice profile can link to a person page. A search by speaker returns that person's own lines with their times.
- A vault holds a list of speech terms in a registry with a vault overlay. faster-whisper decodes with them as hint words. An engine that cannot use them says so in the transcript's facts.
- The throughput of finished restores is kept in the state directory, so the first restore after a restart has an estimate. While a restore waits for its slot, the answer gives the time already waited and its place in the queue.
- The three deferred defects are fixed.

## What stays the same

- Cloud cells do not diarise and keep no voice prints.
- Enrolment stays the owner's own act: the CLI, the console, or the owner's answer to a review item. No agent tool enrols a voice.
- Profile matching alone is never human verification.
- Recordings that are already filed keep their text. Running the new behaviour over them is a separate decision of the person.

## Capabilities

### Modified Capabilities

- `speaker-diarization`: on by default where the sidecar runs; recurring unknown voices; profiles linked to person pages; a search that returns a speaker's lines.
- `multimodal-job-runtime`: diarisation is no longer an opt-in enrichment where its sidecar is installed.
- `automatic-media-processing`: speech terms; the recovery after a CUDA out-of-memory error; a word cut by a window boundary is stored once; a changed token set does not fail transcription.
- `video-frames`: the restore estimate survives a restart and reports a wait for the slot.

## Impact

- Code: `extract.py` (diarisation default, decode options, the out-of-memory path, `_resuming_pipeline`), `speaker_attribution.py`, `voice_profiles.py`, a new local store of voice prints beside it, `speaker_names.py`, `find_corpus.py`, the audit and review queue, `media_restore.py`, a new registry pack `speech-terms.yaml`, `media_models.json` (policy data), the shipped media skill and its generated files.
- Hosts: personal servers with the diarisation sidecar. The sidecar adds a pyannote pass per recording; on a CPU-only host a long recording takes noticeably longer. The cost is measured in task 6.2.
- Privacy: voice prints of people other than the owner are biometric data. They stay on the personal server in the state directory beside the existing profile store, never in vault pages or the search index, and are deleted when the voice is dismissed or its last recording is removed.
- No stored-data migration of pages. The voice-print store and the throughput file are new state files, registered with the registry of state files.
