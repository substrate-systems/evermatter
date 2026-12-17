# Design

## Context

- `read_media` (`commands.py`) selects on the closed kinds `video`, `image` and `preview`. The video read calls `video_frames.sample_stream`, which computes evenly spaced times across the span and decodes one frame for each.
- `embeddings._decode_frames_at` seeks to each time with `backward=True` and converts the first decoded frame. The seek lands on the keyframe at or before the time. `sample_stream` still labels the frame with the time it asked for, so the label is wrong by zero to one keyframe interval. Scene detection in `embeddings.py` and face scan in `face_scan.py` call the same helper.
- `embeddings._sample_video_keyframes` has the same mislabel, and its times feed the indexing timestamps. That sampler belongs to `keep-every-slide-change`.
- The video read has no argument for one time.
- `read_next_action._viewable` offers `read_media` with the hit's media kind. `read_media` has no `audio` kind, so an audio hit gets no move.
- `download_files` returns an authenticated download handle (a link or a command) for a stored original. Its signed grant names one original and expires within minutes. `download_links.py` maps a short id to that grant.
- Agents in hosted chat apps cannot hear audio through MCP. They also cannot fetch Evermatter's bytes into their own code sandbox. They can read an image and numbers.
- `keep-every-slide-change` section 2 adds a window to a video hit's move (its D1) and spoken lines to a windowed read (its D2).

### Findings on the slow window read

The read was traced at v0.240.0, on the code paths below.

1. `video_frames.py` opens the original with `media_store.open_original(read=True)` and passes no deadline.
2. When the original is evicted, `open_original` restores it inline through `_hydrate`, which takes no deadline. The decrypt step in `_decrypted_chunks` runs without one too. The restore reads the whole original, so its cost grows with the file.
3. The frames path never reads the request budget (`request_budget.py`). Image view, by contrast, decodes in a child process that the request deadline bounds (`image_view._decode_in_child`).
4. Decode cost does not grow with the file's length. Lock and slot waits were ruled out.

The root cause is the inline restore of an evicted original, with no deadline. The mislabelled frame times are a second, separate defect.

## Goals / Non-Goals

**Goals**
- Keep every video and audio read inside its request, whether or not the original is on local disk.
- Return the frame on screen at a given time, with its own time.
- Make every frame read report each frame's own time.
- Give an agent a bounded audio excerpt that a person can play, without filing anything.
- Give an agent that cannot hear a measurement it can read: a spectrogram and band energies.
- Give an audio hit a media move.

**Non-Goals**
- Scene detection, frame budgets, batches, re-detection and the indexing sampler's timestamps (`keep-every-slide-change`).
- The spoken lines of a window and the window rule of a hit's move (`keep-every-slide-change` D1 and D2). This change reuses them.
- The passage at a matching line (`surface-cited-recording-passages`).
- Any change to the download handle beyond the optional time range of D6 (the uploads workstream).
- Audio search, speech recognition and diarization.
- Filing an excerpt or a spectrogram as a Source.
- Enabling the audio read on Cloud cells. Their engine selection decides, as it does for the video read.

## Decisions

### D1. An evicted original is restored in the background, never in the request

A local video read, an audio read and an excerpt fetch call `open_original` with `restore="background"` and the request deadline. When the original is evicted, such a call does not call `_hydrate` in the request. It first runs the checks that need no transfer. Then it starts a background restore and answers in 2 seconds or less with `MEDIA_RESTORING`.

- **Checks first.** A store that is not mounted fails at once with `MEDIA_STORE_UNAVAILABLE`, as the `personal-original-eviction` spec requires. An original larger than the hydration capacity fails at once with `MEDIA_HYDRATION_TOO_LARGE`, using the size in its sidecar. A volume without room fails at once with `MEDIA_SPACE_BUSY` and its figures. The check uses the hydration floor (`floor_for(size, hydration=True)`), which the `personal-original-eviction` spec sets for an original above `small_save_bytes`. A store without hydration limits fails at once with `MEDIA_STORE_UNAVAILABLE`. None of them starts a restore.
- **The restore.** The serving process runs the restore on a background thread, one per original, which a process-wide registry keys by path. The thread calls `hydrate_evicted`, which takes the hydration slot as a read does. Only a busy hydration slot is retried, for at most the restore wait, a setting that defaults to 10 minutes. Any other failure, a space refusal included, ends the restore and is recorded under its own code. A read never sees `STORE_BUSY` for a busy slot. After the restore, the thread reopens the original with `read=True`. That records an owner read, so the eviction pass keeps the file for its idle window. The restore needs neither the media worker nor a job row, so it runs with media extraction disabled too, and a running transcription never delays it. A service restart ends the thread, and the next read starts it again.
- **The answer.** `MEDIA_RESTORING` says "restoring, retry later" and names the call to retry. A restore that failed answers the next read with its own code, such as `MEDIA_STORE_UNAVAILABLE`, and that read can start it again.
- **The estimate.** The answer carries an estimate: the original's bytes not yet restored, divided by a throughput. Once the restore has moved bytes for a second, that is its own rate, because throughput swings several-fold between restores on a busy machine or link. Before then it is the throughput of recent restores in this process. It reads `unknown`, never 0, when neither exists or while the thread waits for the hydration slot.
- **A second read.** A read while the restore runs gets `MEDIA_RESTORING` with a fresh estimate. It never gets `STORE_BUSY`, and it starts no second restore.

`restore="background"` is an explicit argument, not a reading of `deadline`. Preview jobs (`media_previews.py`) and downloads (`artifact_recovery.py`) pass a deadline, but it bounds only the hash, not the restore. They and every other caller keep today's inline restore, which this change does not alter.

- **Cloud.** A Cloud frame read keeps its restore: its child takes the vault worker lock, passes a deadline to `hold_original` and answers `VIDEO_BUSY` when a media owner holds the lock (`cloud-video-frame-reads`). The child's frames go through `sample_stream`, so it inherits the truthful times of D3. It keeps its own deadline refusal, `VIDEO_TIMEOUT`, and returns no partial result, as the `cloud-video-frame-reads` spec requires. Its request model does not change, so a Cloud cell refuses `at_sec` with a reason that names the windowed read. The audio read is withheld on Cloud: it decodes in the serving process, and Cloud has no audio engine to select. `audio` joins `CLOUD_WITHHELD_ACTIONS`.

Why not restore with a deadline: a restore cut at the deadline throws away its work, and the next read starts again. A background restore finishes once and serves every later read.

### D2. One exact frame at a time

`read_media(media="video", path, at_sec=T)` returns the frame on screen at `T`: the last frame whose presentation time is at or before `T`. A screen recording or a variable-frame-rate encode can hold one frame for seconds, and the frame after `T` would show the next slide. The read seeks to the keyframe at or before `T`. It decodes forward without converting frames to images until the next frame would start after `T`, and converts only the frame before it. Its metadata keeps the existing `timestamp_sec`, which now holds that frame's own presentation time, and adds `requested_sec`.

Every time counts in seconds from the file's start, the earliest start of its tracks, as a player counts. A track that starts later keeps the file's times: after a stream-copy cut the audio starts at the cut and the video at the next keyframe. The frame and the sound at one time then come from the same moment of the file. The audio read (D5) counts the same way. A transcript counts from the start of its audio track. That is the file's start, except where the audio starts later than another track. There, a transcript time names a moment that is later by the gap on the file's clock. This change does not move transcripts onto the file's clock, because the transcript's decoders and the diarisation would all move together. A separate change moves them, and a change that pairs spoken lines with frames depends on it.

Where `T` comes before the video's first frame, nothing is on screen. The read returns the first frame, and its outcome says so.

A new decode helper does this, and only the media read calls it. Scene detection and face scan keep calling `embeddings._decode_frames_at` with the same signature and arguments. Its owner corrects some of the pictures it returns in their own change.

`at_sec` cannot be combined with `start_sec`, `end_sec` or an explicit `max_frames` above 1. The default `max_frames` does not count. Such a call fails with `BAD_RANGE` and names the conflict. `at_sec` below 0 fails with `BAD_RANGE`. When the duration is known, `at_sec` at or past the end fails with `BAD_RANGE` and names it. When it is unknown, the read returns the last frame it decodes at or before `T`.

**Timestamp error.** The reported time is the converted frame's own presentation time, so the label error is zero. The frame is the one displayed at `T`.

**Forward-decode cap.** Some encodes place keyframes only at scene cuts, so one keyframe interval can last minutes. The read caps forward decoding at a frame count that the probe in task 1 sets. The probe set its default to 1,500 frames, the setting `video_frames_decode_cap`: that keeps the probe's 1080p H.264 scene-cut-only read within the exact-frame target below. When the cap is hit before `T`, the read fails with `FRAME_DECODE_CAP`. It says that the cap was reached before `T` and names the last time it decoded. An earlier frame would answer a different question under the right label.

### D3. Frame reads report their own times

Every frame that `sample_stream` returns carries its decoded presentation time, never the time it asked for. A video read without a window reads the window from 0 to a known duration. With an unknown duration it keeps the sequential first-frames sampling that the `video-frames` spec's Windowed Sampling requirement sets.

A window read sorts its sample times and compares their spacing with the snapping threshold, a setting that defaults to 10 seconds. At or above the threshold, it takes the keyframe at or before each sample time, labelled with that keyframe's own time; that costs one decoded frame, as today. Below it, it decodes forward. The rule needs no keyframe positions, and the forward-decode cap bounds an interval longer than the threshold. Where a keyframe lies before the window's start, it decodes forward to the first frame inside the window. Within one keyframe interval it keeps decoding forward to the next sample time instead of seeking again. Each returned frame lies inside the window, start and end included. The forward-decode cap of D2 applies: when the cap stops decoding first, the read returns the frames it reached inside the window and says that the cap stopped it.

The indexing sampler, `embeddings._sample_video_keyframes`, is out of scope: `keep-every-slide-change` owns its frame times, and this change leaves it unchanged and documents the exemption.

### D4. Latency targets

Task 1's probe confirmed or amended each target before release; an amendment is recorded here. The probe's rerun after the exact read and the window read were built (task 5.1) met every target below, so none was amended.

- **Exact frame.** For H.264 at 1080p with a keyframe interval of 10 seconds or less, one exact frame from a local original returns in 5 seconds or less at p95.
- **Timestamp error.** One frame or less, as D2 states.
- **Restoring answer.** `MEDIA_RESTORING` comes in 2 seconds or less.
- **Every video read.** A read finishes within the request budget less its delivery reserve. An overview read whose sample spacing is at or above the snapping threshold decodes one frame per candidate, as today. A window read decodes twice as many candidates as the frames it returns (`CANDIDATE_MULTIPLIER` in `video_frames.py`), and a dense window costs up to one keyframe interval per candidate, bounded by the cap.

Frame reads check the request deadline between decoded frames. A window read that reaches the deadline returns the frames it has, with `not_shown_reason` set to `time`, as image view does. An exact read that reaches it fails in the request with a reason. Neither moves to a background job.

### D5. One audio read

`read_media(media="audio", path, start_sec, end_sec)` reads a range of an audio file, or the first audio track of a video. The path's extraction kind in `media_types.py` must be `audio` or `video`; any other file fails with `NOT_AUDIO`. A file without an audio track fails with `NO_AUDIO_TRACK`.

- **Range.** A missing `start_sec` reads from 0. A missing `end_sec` reads to 60 seconds after `start_sec`. A range longer than 60 seconds is cut to its first 60 seconds. A range past the end is cut at the end. The reply reports the requested and the effective range. Invalid ranges fail with `BAD_RANGE`, as the video read does.
- **Accuracy.** The read decodes from the packet before `start_sec` and trims at the sample. The effective range matches the request to within one second.
- **Reply.** One metadata block, one spectrogram image (D7) and one excerpt handle (D6). The metadata names the path, duration, ranges, codec, sample rate, channel count, `lossy`, the band energies, the peak and the RMS level.
- **Access.** The read and its mint apply the vault confinement and access checks of the video read, and the frame release gate, `release_allows_frames`, which needs full release. A file the gate withholds refuses as `NOT_FOUND`, as a withheld video does.
- **Soft fail.** Without the media extra, the read fails with `AUDIO_DEPS_MISSING` and names the package. The video and image reads are unchanged.

60 seconds bounds the excerpt and the decode work. It covers a musical passage under discussion and a hit's 30-second window. The 60-second cap, the 15-second window half and the spectrogram's 1,024-pixel edge are settings with these defaults, beside `video_frames_tool_cap`.

### D6. The excerpt uses the existing download handle

The excerpt uses the authenticated download handle that `download_files` returns, with no new handle shape. It is always an https link, never inline bytes: an excerpt can exceed the 4 MiB cap of native delivery.

- **The grant.** The signed claim gains one optional key beside `artifact`: `range`, a time range of the named original in seconds. The `artifact` descriptor keeps its fixed key set, so the transfer route's descriptor comparison is unchanged. A claim with no `range` names the whole original. The claim check accepts `range` and keeps refusing any other key it does not expect, because a signed credential fails closed. The short id in `download_links.py` names the claim unchanged.
- **The mint.** The audio read mints the claim from the original's recorded identity: the `binary_sha256` and `binary_size` that `originals.original_state` reads from its sidecar. Minting never stages, holds or re-hashes the original. The read has already opened the original, so a mint never meets an evicted file. The read mints the claim only for the effective range of D5, so a fetch never decodes more than 60 seconds.
- **No handle.** When this deployment cannot mint a handle, for example without HTTPS or a signing root, the reply keeps the measurement and states that the excerpt is unavailable here, with the reason that `download_files` gives.
- **The fetch.** The fetch holds the original as the whole-file download does, with the background restore of D1. It verifies the held original against the recorded identity before decoding. Then it decodes the range, encodes FLAC and streams it, keeping nothing in the vault. It takes the download route's slot without blocking, as `artifact_recovery.stage` does. The ranged route answers a person's link plainly: a restoring original gets HTTP 503 with the code `MEDIA_RESTORING`, its estimate and a `Retry-After` header, and a busy slot gets HTTP 503 with the code `EXCERPT_BUSY` and a `Retry-After` header. Neither becomes `ORIGINAL_UNAVAILABLE`.
- **Authority is live at the fetch.** The fetch checks the link holder's release before it starts any restore, so a holder who lost access starts none. After the range decodes, the fetch checks the origin session first, then the release and the grant. Nothing awaits between that last check and the send, as on the whole-file route.
- **Who may get a link.** The read mints no link for a caller who may measure the recording but not download it, and none for a recording with more channels than FLAC holds.
- **Other answers.** The route answers a store fault as the whole-file route does: 409 for an original too large to restore, 503 for an unreachable store, and 503 with `Retry-After` for `MEDIA_RESTORE_EXPIRED`. A refusal for lack of disk space is rebuilt in the link holder's view, so a non-owner never sees the owner's disk figures. A failed decode names no vault path.
- **Playback.** The route serves the FLAC inline, so a phone or browser plays it as well as saving it.

FLAC keeps the decoded samples without a second lossy generation, so an excerpt of a lossy source adds no new loss. The raw samples of 60 seconds of 16-bit stereo audio at 48 kHz take about 11.5 MB, and FLAC stores them in less.

The excerpt is not a Source and gets no page. An agent that wants to keep a passage saves its time range in its notes.

### D7. The measurement an agent can read

**Spectrogram.** A short-time Fourier transform over the effective range, with a Hann window sized to give bins near 10 Hz at the file's sample rate. The image is a PNG with a linear frequency axis from 0 to the Nyquist frequency, time across, and level in dBFS on a fixed scale. It has labelled axes in kHz and seconds, so a model can read values off it. Its longest edge is 1,024 pixels. PNG keeps fine detail that JPEG would smear near the band edge.

**Band energies.** One-third-octave bands with the base-10 nominal centres of IEC 61260-1, from 20 Hz to 20 kHz, cut at the Nyquist frequency. Each band reports its RMS level in dBFS for each channel over the range. The band energies use their own transform, with bins narrow enough to resolve the 20 Hz band; the spectrogram's bins are coarser than the lowest bands. The read also reports the peak and the RMS level of each channel.

**Lossy codecs.** `lossy` comes from the decoder's codec descriptor: `true`, `false` or `unknown`. When it is `true`, the reply states that lossy encoders often remove content near and above a cut-off, so this measurement cannot settle what the recording held near its band edge. When it is `false`, the reply states that a lossless file can still hold audio that was lossy at an earlier stage.

The read only measures. It names no instrument, genre or quality grade; the agent interprets.

### D8. An audio hit's media move

Adding `audio` to `read_media`'s kinds gives audio hits a move through `_viewable` with no new branch. The move's words fit audio: it offers to read the audio around the time, never to show it. When the hit carries `transcript_match_at`, the move adds the window of `keep-every-slide-change` D1: 15 seconds each side, starting no earlier than 0. A hit without a matched time keeps the plain call, which reads the first 60 seconds. The move's `say` stays within its bound. The window rule lives in one helper in `read_next_action.py` (D9), never in a second copy.

### D9. Order and ownership

- This change and `keep-every-slide-change` section 2 (its D1 and D2) share the video read in `video_frames.py` and the next-action code in `read_next_action.py`. Section 2 has not started, so this change lands first, and section 2 rebases onto it. Its owner hears this in one exchange.
- D8 adds the window rule of `keep-every-slide-change` D1 in one place, a helper in `read_next_action.py`, and uses it for audio hits. Section 2 then uses the same helper for video hits instead of writing its own window, so its tasks 2.1 and 2.2 shrink.
- The indexing sampler's mislabel belongs to `keep-every-slide-change`. This change reports it to that owner and does not fix it.

## Risks / Trade-offs

- **A restore never finishes.** A too-large original is refused before any restore starts. A restore that fails answers the next read with its own code, and that read can start it again. A service restart ends the thread, and the next read starts it again.
- **A restore competes with requests.** The thread runs in the serving process and takes the hydration slot as an inline restore would today. Mitigation: one thread per original, and the slot's existing capacity bounds the total.
- **A restore estimate is wrong.** Throughput varies with the store and the network. Mitigation: each read recomputes the estimate from the bytes not yet restored, from this restore's own rate once it has moved bytes for a second, and it reads `unknown` before then when there is no recent throughput. The answer names which rate it used.
- **Scene-cut-only encodes.** One keyframe interval can last minutes. Mitigation: the forward-decode cap, with the real time reported when it is hit.
- **The 60-second cap is too short for a long passage.** Mitigation: an agent reads consecutive ranges. Each read reports its effective range.
- **A spectrogram misread by a model.** Mitigation: the band energies give the same facts as numbers, and the lossy statement travels with both.

## Migration Plan

No stored data changes. The video read's times change from requested times to decoded times; a caller that compared them by equality sees decoded values. Rollback: revert the read changes; nothing was filed.
