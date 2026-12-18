# Tasks

## 1. Synthetic probe

- [x] 1.1 Write a bounded probe that generates synthetic videos in a temporary directory and reads frames from them. The grid: keyframe intervals of 1, 2, 5, 10 and 60 seconds, scene-cut-only, and a variable-frame-rate screen recording that holds frames for seconds; H.264 and HEVC; faststart, moov-at-end and fragmented layouts; `T` at the start, middle and end of a keyframe interval; a non-zero start time and a negative first presentation time.
- [x] 1.2 Make the probe measure, for each cell: wall time per stage (open, seek, decode, convert, encode), frames decoded, the label error (reported time minus the frame's own time) and the seek error (the frame's time minus `T`).
- [x] 1.3 Make the probe report a codec that the installed encoder lacks as "not run", never as passed.
- [x] 1.4 Add a separate restore measure on a temporary vault with a filesystem store: an evicted original, the time to the `MEDIA_RESTORING` answer, the background restore's duration, and its estimate against that duration.
- [x] 1.5 Run the probe on the current read to record the label error before the change. Keep the run record private; the pull request states the outcome only.

## 2. Frame reads

- [x] 2.1 Tell the owner of `keep-every-slide-change` that this change lands before their section 2, which rebases onto it and reuses the window helper of task 4.5, that `_sample_video_keyframes` has the same label error, and that the fix stays with them.
- [x] 2.2 Test the evicted-original path: `MEDIA_RESTORING` in 2 seconds or less; one restore for repeated reads; `MEDIA_RESTORING`, never `STORE_BUSY`, while the hydration slot is busy; `MEDIA_STORE_UNAVAILABLE` for an unmounted store or missing hydration limits, `MEDIA_HYDRATION_TOO_LARGE`, and `MEDIA_SPACE_BUSY` at the hydration floor, each at once with no restore; a busy slot retried only within the restore wait; a space refusal during the restore answered as `MEDIA_SPACE_BUSY` on the next read; a failed restore's code on the next read; the restored original kept through an eviction pass within the idle window; and the inline restore kept for every caller without `restore="background"`, including a preview job and a download that pass a deadline.
- [x] 2.2a Test the restore while the media worker runs a long job and while media extraction is disabled: the restore runs in the serving process, writes no job row, and a later read returns the frames.
- [x] 2.3 Test the estimate: from the bytes not yet restored and the restore's own rate once under way, else this process's recent restore throughput; `unknown` when neither exists and while the restore waits for the hydration slot; the answer names which rate it used.
- [x] 2.4 Add the `restore="background"` argument to `open_original` and pass it with the request deadline only from the local video read, the audio read and the excerpt fetch. Run the no-transfer checks first. Add the restore thread with its process-wide registry keyed by path; it calls `hydrate_evicted`, waits for a busy slot, then reopens the original with `read=True`. Keep its progress and throughput in memory.
- [x] 2.4a Make a Cloud cell refuse `at_sec` with a reason that names the windowed read, and add `audio` to `CLOUD_WITHHELD_ACTIONS`. Test that Cloud frame reads keep their restore, lock and busy behaviour, keep `VIDEO_TIMEOUT` at the deadline with no partial result, write no job, and carry decoded times. Give the `audio` entry a lift check that is always false, and test that audio is withheld on Cloud.
- [x] 2.5 Test the exact frame read on generated short clips: the frame on screen at `T` on a constant-rate clip and on a screen recording that holds a slide, `timestamp_sec` as its own time and `requested_sec` as `T`, `T` on a keyframe, `T` past a known end, an unknown duration, the default `max_frames` (made `None` so an explicit 8 is told apart), and each conflicting argument.
- [x] 2.6 Test the window read: sorted sample times; keyframes labelled with their own times when the sample spacing is at or above the snapping threshold, at one decoded frame each; forward decoding below it; forward decoding to the window's start; every frame inside the window and none before its start; and no requested time reported as a frame time.
- [x] 2.6a Test a read without a window: with a known duration it reads from 0 to the duration and reports decoded times only; with an unknown duration it keeps sequential first-frames sampling with decoded times.
- [x] 2.7 Test the forward-decode cap on a scene-cut-only clip: `FRAME_DECODE_CAP` on an exact read, no frame before the target or the window start, the window read's statement that the cap stopped it, and the last time decoded.
- [x] 2.8 Keep scene detection, face scan and `embeddings._decode_frames_at` unchanged: the change's diff leaves their decoding untouched (it only names the shared fallback frame count once), so their own tests cover them, and no test pins which helper they call.
- [x] 2.9 Add a new exact-frame decode helper that only the media read calls, with `at_sec`, forward decoding without conversion, sorted window sampling and the cap. Keep `_decode_frames_at`'s signature and arguments; its owner corrects some of its pictures in their own change. Set the cap's default from the probe's scene-cut-only cells.
- [x] 2.10 Test the deadline: a window read that reaches it returns the frames it has with `not_shown_reason` set to `time`; an exact read fails in the request; neither leaves a background job.
- [x] 2.11 Test that the unwindowed sampler `_sample_video_keyframes` is unchanged by this change, and that design D2 and the spec document it as exempt, with its frame times left to `keep-every-slide-change`.

## 3. Audio read

- [x] 3.1 Test the range rules on generated tones: defaults, the 60-second cut, the end cut, the effective range within one second, `BAD_RANGE`, `NOT_AUDIO` and `NO_AUDIO_TRACK`.
- [x] 3.2 Test the measurement on generated signals: a 1 kHz tone lands in its band; a signal low-passed at 16 kHz shows no energy above it on the spectrogram and in the bands; a 32 kHz file stops its bands below 16 kHz.
- [x] 3.3 Test `lossy` and its statement for one lossy codec, one lossless codec and a codec whose descriptor gives no answer.
- [x] 3.4 Test the audio read's checks: confinement and access as the video read's, the frame release gate with full release only, `NOT_FOUND` for a withheld file, and `MEDIA_RESTORING` for an evicted original.
- [x] 3.5 Add the `audio` kind to `read_media`, the audio read module, the spectrogram, and the band energies on their own transform fine enough for the 20 Hz band. Make the 60-second cap, the 15-second window half and the 1,024-pixel edge settings with those defaults.
- [x] 3.6 Test `AUDIO_DEPS_MISSING` on an install without the media extra, and that the video and image reads still work there.

## 4. Excerpt and media move

- [x] 4.1 Test the claim: a claim with `range` beside `artifact` fetches FLAC of that range, typed `audio/flac` and named from the original's stem and the range; a claim without one fetches the whole original as before; the `artifact` descriptor keeps its key set; the claim check refuses a range that is not finite, starts below 0, ends before it starts or exceeds the cap; every whole-file route refuses a ranged claim; a short id names a range claim unchanged; a claim with any other unexpected key is still refused.
- [x] 4.1a Test the mint and the fetch's check: the claim carries the sidecar's recorded SHA-256 and size; the mint reads no bytes of the original; a fetch whose held original no longer matches the recorded identity refuses before decoding; a deployment that cannot mint a handle keeps the measurement and states why the excerpt is unavailable.
- [x] 4.2 Test a handle fetch: the caller's authentication, a link and never inline bytes, nothing filed in the vault, HTTP 503 with `MEDIA_RESTORING` and `Retry-After` for an evicted original, and HTTP 503 with `EXCERPT_BUSY` and `Retry-After` at once when the download slots are taken.
- [x] 4.3 Add the optional `range` key beside `artifact` in the signed claim that `download_files` mints, the claim check's acceptance of it, and the range decode and FLAC stream to its fetch route. Tell the owner of uploads.
- [x] 4.4 Test an audio hit's move: the window from `transcript_match_at`, the start at 0, the plain call without a matched time, and the `say` bound with the longest tool names.
- [x] 4.5 Add the window rule of `keep-every-slide-change` D1 as one helper in `read_next_action.py`, and give audio hits the move through `_viewable` with it.
- [x] 4.6 Regenerate the MCP schema fixtures, the tool-surface contract and the hosted renders; `tests/test_mcp_schema_fidelity.py` and `tests/test_tool_surface_contract.py` pass.

## 5. Proof and delivery

- [x] 5.1 Rerun the probe before release. It confirms the provisional targets when the label error is zero, the seek error is one frame or less, an exact H.264 1080p frame with a keyframe interval of 10 seconds or less takes 5 seconds or less at p95, every read finishes within the request budget less its reserve, and the restoring answer comes in 2 seconds or less. Record any amended target in design D4 and the spec before release.
- [x] 5.2 Real-model check on the subscription with generated media: an agent reads an exact frame and reports its time, reads a passage's spectrogram and repeats the lossy statement, and passes on the excerpt's download handle.
- [x] 5.2a Update the scaffold's media skill for the exact frame, the audio read, the restoring answer and the excerpt link, regenerate the plugin copies, and pass the skill contract check.
- [x] 5.3 Add a user note for the exact frame and the audio read.
