# video-frames Specification

## Purpose
Let a connected MCP client see what a vault video contains. The client reads sampled,
deduplicated keyframes inline, then narrows to a time window around a search hit,
without downloading the video.

## Requirements

### Requirement: Inline Video Keyframe Retrieval

The system SHALL provide a read-only MCP tool `read_media` (legacy alias `get_video_frames`) whose video read returns sampled frames inline as JPEG image blocks, after one metadata block with the resolved path, the duration when known, and each frame's index and own presentation time in seconds. It SHALL need no HTTP fetch. Frames SHALL be taken at evenly spaced sample times across the span, near-duplicates SHALL be collapsed by perceptual hashing, and block order SHALL match the metadata.

#### Scenario: Client analyzes a video without downloading it

- **WHEN** a connected MCP client calls `read_media` for video with a vault-relative path to an indexed or unindexed video file
- **THEN** the tool result contains a metadata block plus one image content block per sampled frame, each with its own presentation time, and the client needs no `/download` round-trip

#### Scenario: Static video collapses to fewer frames

- **WHEN** the sampled candidates are visually near-identical
- **THEN** near-duplicates are collapsed, fewer frames than `max_frames` may return, and the metadata reports how many candidates were dropped by deduplication

### Requirement: Bounded Payload

The tool SHALL bound its payload: `max_frames` defaults to 8 and is clamped to
`[1, cap]` where the cap defaults to 16 and MAY be overridden by
`EXOMEM_VIDEO_FRAMES_TOOL_CAP` (unparseable or non-positive values fall back to the
default cap). Clamping SHALL be silent, with the effective value reported in the
metadata. Returned JPEGs SHALL be downscaled to a bounded longest edge (768px) at fixed
quality; encoding bounds SHALL NOT be client-negotiable parameters.

#### Scenario: Excessive request clamps to the cap

- **WHEN** a client calls the tool with `max_frames=999`
- **THEN** at most 16 frames return and the metadata reports the effective maximum

#### Scenario: Oversized source frames are downscaled

- **WHEN** the video's frames exceed 768px on their longest edge
- **THEN** every returned JPEG's longest edge is at most 768px

### Requirement: Windowed Sampling

The tool SHALL accept optional `start_sec` and `end_sec` to confine sampling to a time
window, enabling overview-then-drill-down analysis. Returned timestamps SHALL fall inside
the clamped window. Invalid windows (`start_sec < 0`, `end_sec ≤ start_sec`, or
`start_sec` at or past the video's end) SHALL fail with `BAD_RANGE`. When the video's
duration is unknown, an unwindowed call SHALL fall back to sequential first-frames
sampling, and a windowed call SHALL fail structurally with a hint to retry without a
window.

#### Scenario: Drill-down around a search hit

- **WHEN** a client re-calls the tool with `start_sec`/`end_sec` bracketing a timestamp
  surfaced by `search_memory` (`scene_match_at` or `clip_match_at`)
- **THEN** all returned frames' timestamps lie within that window

#### Scenario: Window past the end of the video

- **WHEN** `start_sec` is at or beyond the video's duration
- **THEN** the call fails with `BAD_RANGE` naming the video's duration

### Requirement: Vault Confinement and Typed Errors

The tool SHALL resolve paths with the canonical vault containment helper: paths escaping
the vault root fail with `INVALID_PATH`, missing files with `NOT_FOUND`, and paths whose
extension is not a known video type with `NOT_A_VIDEO`. Corrupt containers, streamless
files, and total decode failure SHALL fail with `NO_DECODABLE_FRAMES`. All failures SHALL
surface as structured `CODE: reason` tool errors, never unhandled tracebacks.

#### Scenario: Path traversal is refused

- **WHEN** a client calls the tool with a path containing `..` that escapes the vault
- **THEN** the call fails with `INVALID_PATH` and no filesystem access occurs outside the
  vault root

#### Scenario: Non-video file is refused

- **WHEN** a client calls the tool on a markdown page or image file
- **THEN** the call fails with `NOT_A_VIDEO`

### Requirement: Soft-Fail Without Media Dependencies

The tool SHALL always be registered — no environment gate — and SHALL soft-fail with
`VIDEO_DEPS_MISSING` naming the missing dependency when PyAV or Pillow is absent.
On-demand frame decoding SHALL NOT be gated by `EXOMEM_DISABLE_MEDIA_EXTRACTION` (which
governs background ingestion) nor by `EXOMEM_VIDEO_SCENE_FRAMES` (which governs
ingestion-time frame persistence).

#### Scenario: Lean install degrades structurally

- **WHEN** the tool is called on a server installed without the media extra
- **THEN** the call fails with `VIDEO_DEPS_MISSING` naming the missing package, and the
  tool remains listed in the MCP tool set

#### Scenario: Ingestion switches do not affect the tool

- **WHEN** `EXOMEM_DISABLE_MEDIA_EXTRACTION` is set and `EXOMEM_VIDEO_SCENE_FRAMES` is
  unset
- **THEN** the video read still decodes and returns frames normally

### Requirement: MCP-Only Surface

The tool SHALL be exposed on the MCP surface only: no REST route, CLI subcommand, or
OpenAPI path SHALL be generated for it, and existing REST/CLI behavior SHALL be
byte-identical. The tool SHALL carry a read-only annotation and SHALL be
registry-generated (docstring-as-description, signature-as-schema) like other commands.

#### Scenario: REST and CLI surfaces are unchanged

- **WHEN** the REST facade's OpenAPI document and the CLI's subcommand list are generated
- **THEN** neither contains `read_media` or `get_video_frames`, and all previously existing entries are
  unchanged

### Requirement: A Video Read Never Restores An Evicted Original Inside The Request

A local video read SHALL call `media_store.open_original` with `restore="background"` and the request deadline. When the original is evicted, the read SHALL NOT restore it inside the request. It SHALL start one background restore and answer `MEDIA_RESTORING` in 2 seconds or less.

If a restore would register a new canonical Source copy on a read-only vault, the read SHALL instead answer `MEDIA_RESTORE_READ_ONLY` without starting a restore.

#### Scenario: A read needs a new canonical Source copy

- **WHEN** the caller can read the original but its restore needs new custody on a read-only vault
- **THEN** the read reports the read-only restriction and starts no transfer

#### Scenario: An evicted original

- **WHEN** a client calls `read_media` for a video whose original is evicted from local disk and eligible for restore
- **THEN** the call answers `MEDIA_RESTORING` in 2 seconds or less and names the call to retry
- **AND** a restore of that original is running

### Requirement: Restore Checks That Need No Transfer Come First

Before it starts a restore, a read SHALL fail at once with `MEDIA_STORE_UNAVAILABLE` when the store is not mounted or has no hydration limits, with `MEDIA_HYDRATION_TOO_LARGE` when the sidecar's size exceeds the hydration capacity, and with `MEDIA_SPACE_BUSY` when the volume lacks room at the hydration floor. None SHALL start a restore.

#### Scenario: An unmounted store

- **WHEN** a client reads an evicted video while its media store is not mounted
- **THEN** the call fails with `MEDIA_STORE_UNAVAILABLE`, not `MEDIA_RESTORING`, and no restore starts

#### Scenario: A full volume

- **WHEN** a client reads an evicted video above the small-save size, and the volume cannot take it above the upload floor
- **THEN** the call fails with `MEDIA_SPACE_BUSY` and its figures, not `MEDIA_RESTORING`

### Requirement: The Restore Runs In The Serving Process

The serving process SHALL run each restore on a background thread, at most one per original, and SHALL need neither the media worker nor a job row. The thread SHALL call `hydrate_evicted` and then reopen the original as an owner read. It SHALL retry only a busy hydration slot, within the configured restore wait. Any other failure SHALL end the restore and answer the next read with its own code.

#### Scenario: A space refusal during the restore

- **WHEN** the volume runs out of room while the restore runs
- **THEN** the restore ends, and the next read answers `MEDIA_SPACE_BUSY`, not `MEDIA_RESTORING`

#### Scenario: A restore while a transcription runs

- **WHEN** the media worker runs a long transcription and a read finds its original evicted
- **THEN** the restore runs at once in the serving process, and a later read returns the frames

#### Scenario: A restore with media extraction disabled

- **WHEN** the service runs with media extraction disabled and a read finds its original evicted
- **THEN** the read answers `MEDIA_RESTORING`, and a later read returns the frames

#### Scenario: A retry within the idle window

- **WHEN** a restore finishes and an eviction pass runs before the caller retries, within the configured idle window
- **THEN** the pass leaves the restored original in place, and the retry reads it

### Requirement: Only Media Reads Restore In The Background

`open_original` SHALL restore an evicted original in the background only when its caller passes `restore="background"`. Only the local media read and the excerpt fetch SHALL pass it. Every other caller, such as preview jobs and downloads, SHALL keep the inline restore, whether or not it passes a deadline.

#### Scenario: A preview job with a deadline

- **WHEN** a preview job opens an evicted original and passes a deadline
- **THEN** the original is restored inline, as before, and no background restore starts

### Requirement: The Restoring Answer Carries An Estimate

`MEDIA_RESTORING` SHALL carry an estimate from the bytes not yet restored and a throughput: this restore's own once it has moved bytes for a second, else that of recent restores in this process. The answer SHALL say which of the two the estimate comes from. The estimate SHALL read `unknown`, never 0, when neither throughput exists or while the restore waits for the hydration slot. A read while the restore runs SHALL get `MEDIA_RESTORING`, never `STORE_BUSY`, and SHALL start no second restore.

#### Scenario: A second read during the restore

- **WHEN** a client repeats the call while the restore runs
- **THEN** the call answers `MEDIA_RESTORING` with a fresh estimate, and no second restore starts

#### Scenario: The first restore in this process

- **WHEN** the first restore since the service started has moved bytes for less than a second
- **THEN** the answer's estimate reads `unknown`

#### Scenario: A restore that has run for a while

- **WHEN** a restore has moved bytes for more than a second
- **THEN** the estimate comes from that restore's own rate, and the answer says so

### Requirement: Cloud Frame Reads Keep Their Restore

A Cloud frame read SHALL keep its current restore, lock and busy behaviour, its `VIDEO_TIMEOUT` refusal at the deadline and its rule of no partial result, and SHALL write no job. Its frames SHALL carry their decoded times. On a Cloud cell, `at_sec` SHALL fail with a reason that names the windowed read.

#### Scenario: An exact frame on a Cloud cell

- **WHEN** a client sends `at_sec` to a Cloud cell
- **THEN** the call fails, naming the windowed read as the alternative, and no job is written

### Requirement: An Exact Frame At A Time

`read_media(media="video", path, at_sec=T)` SHALL return the frame on screen at `T`: the last frame presented at or before `T`, else the first frame. It SHALL seek to the keyframe at or before `T` and decode forward, through a helper that only the media read calls. `timestamp_sec` SHALL hold the frame's own time and `requested_sec` SHALL hold `T`. An outcome SHALL lead the result and say what is on screen at `T`. Times SHALL count from the file's start, the earliest start of its tracks.

#### Scenario: A frame between keyframes

- **WHEN** a client asks for `at_sec` 750 in a 25-frames-per-second video whose keyframes fall every 10 seconds
- **THEN** the read returns the frame displayed at 750 seconds, not the keyframe at 740 seconds
- **AND** its `timestamp_sec` is that frame's own presentation time

#### Scenario: A slide held on screen

- **WHEN** a screen recording holds one frame from 740 to 760 seconds and a client asks for `at_sec` 750
- **THEN** the read returns the frame that starts at 740 seconds, not the next slide

#### Scenario: A time before the first frame

- **WHEN** a file's video starts 2 seconds after the file and a client asks for `at_sec` 1
- **THEN** the read returns the first frame, with `timestamp_sec` 2
- **AND** its outcome says that nothing is on screen at 1 second and that the first frame appears at 2 seconds

#### Scenario: A time past the end

- **WHEN** a client asks for an `at_sec` at or past the video's known end
- **THEN** the call fails with `BAD_RANGE` naming the video's duration

### Requirement: Other Frame Decoders Keep Their Interface

`embeddings._decode_frames_at` SHALL keep its signature. Scene detection and face scan SHALL keep calling it, and SHALL NOT call the media read's exact-frame helper.

#### Scenario: Scene detection after this change

- **WHEN** scene detection decodes the frames of a video after this change
- **THEN** it calls `_decode_frames_at` with the same arguments as before, and its pictures are unchanged by this change

### Requirement: The Exact Frame Argument Stands Alone

`at_sec` SHALL NOT be combined with `start_sec`, `end_sec` or an explicit `max_frames` above 1; the default `max_frames` does not count. Such a call SHALL fail with `BAD_RANGE` and name the conflicting arguments.

#### Scenario: A time and a window together

- **WHEN** a client sends `at_sec` with `start_sec` and `end_sec`
- **THEN** the call fails with `BAD_RANGE` and names `at_sec` and the window arguments

#### Scenario: A time with the default frame count

- **WHEN** a client sends `at_sec` and no `max_frames`
- **THEN** the read returns the frame on screen at that time

### Requirement: Frame Reads Report Each Frame's Own Time

Every frame that a video read returns SHALL carry its decoded presentation time, never the time the read asked for. Every returned frame SHALL lie inside the window, start and end included.

#### Scenario: A window shorter than a keyframe interval

- **WHEN** a client reads a 4-second window that starts 3 seconds after a keyframe, in a video whose keyframes fall every 10 seconds
- **THEN** every returned frame's presentation time lies inside the window, and no frame is the keyframe before the window

#### Scenario: An overview of a long recording

- **WHEN** a client reads eight frames across a two-hour recording whose keyframes fall every 10 seconds
- **THEN** each frame is a keyframe labelled with its own time, and each costs one decoded frame

### Requirement: Sparse Samples Snap To Keyframes

Where a window read's sample spacing is at or above the configured snapping threshold, it SHALL take the keyframe at or before each sample time, labelled with that keyframe's own time; below it, it SHALL decode forward. Where that keyframe lies before the window's start, the read SHALL decode forward to the first frame inside the window.

#### Scenario: A sparse window that starts mid-interval

- **WHEN** a sparse window read's first sample lies 3 seconds after a keyframe that is before the window's start
- **THEN** the read decodes forward and returns the first frame inside the window, with its own time

### Requirement: A Read Without A Window Reports Decoded Times

A video read without a window SHALL read the window from 0 to a known duration. With an unknown duration it SHALL keep the sequential first-frames sampling and report each frame's decoded time.

#### Scenario: An unwindowed read of a video of unknown length

- **WHEN** a client reads a video of unknown duration with no window
- **THEN** the read samples the first frames in order, and each carries its decoded time

### Requirement: The Indexing Sampler Is Out Of Scope

The indexing sampler, `embeddings._sample_video_keyframes`, SHALL stay unchanged by this change. The `keep-every-slide-change` change owns its frame times.

#### Scenario: The indexing sampler is exempt

- **WHEN** a reader looks for the scope of the frame-time requirement
- **THEN** the indexing sampler is documented as exempt and left unchanged, and its frame times stay with `keep-every-slide-change`

### Requirement: Forward Decoding Is Capped

A frame read SHALL cap forward decoding from a keyframe at a frame count that the configuration sets. It SHALL NOT return a frame before its target time or its window start. When the cap stops an exact read first, the read SHALL fail with `FRAME_DECODE_CAP` and name the last time it decoded. A window read SHALL return the frames that it reached inside the window and say that the cap stopped it.

#### Scenario: Keyframes only at scene cuts

- **WHEN** a client asks for a time 5 minutes after the last keyframe in a video that places keyframes only at scene cuts
- **THEN** the call fails with `FRAME_DECODE_CAP`, says that the cap was reached before the requested time, and names the last time it decoded

### Requirement: A Video Read Finishes Within Its Request Budget

These targets SHALL hold until the probe confirms or amends them before release. For H.264 at 1080p with a keyframe interval of 10 seconds or less, one exact frame from a local original SHALL return in 5 seconds or less at p95, with a timestamp error of one frame or less. Every video read SHALL finish within the request budget less its delivery reserve, checking the deadline between decoded frames. A read that cannot finish SHALL leave no background job.

#### Scenario: An exact frame near the end of a long recording

- **WHEN** a client asks for a frame near the end of a two-hour local H.264 1080p recording with a 10-second keyframe interval
- **THEN** the read returns in 5 seconds or less, with the frame's own time

### Requirement: A Read At Its Deadline Returns What It Has

A window read that reaches the request deadline SHALL return the frames it has decoded, with `not_shown_reason` set to `time`, as image view does. An exact read that reaches it SHALL fail in the request and name the reason.

#### Scenario: A read that runs out of time

- **WHEN** a window read reaches the request deadline after decoding some of its frames
- **THEN** it returns those frames with `not_shown_reason` set to `time`, and no background job is left running for it

#### Scenario: An exact read that runs out of time

- **WHEN** an exact read reaches the request deadline before it finds its frame
- **THEN** the call fails in the request and names the reason
