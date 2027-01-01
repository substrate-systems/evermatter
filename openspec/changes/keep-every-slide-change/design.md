## Context

**What exists (`video-scene-frames`, behind `EVERMATTER_VIDEO_SCENE_FRAMES`):**
- **Detection.** `embeddings.embed_video_scenes` runs in the media worker's picture-search step (`media_worker._run_clip`):
  1. `_iter_iframe_metrics` decodes I-frames only, at 64×64 grayscale, thinned to one per `max(2, duration/900)` seconds. Detection sees no other frame, so a slide change between two I-frames shows at the next I-frame.
  2. `detect_scenes` cuts a boundary when the average-hash distance exceeds 10 of 64 bits or the histogram distance exceeds 0.35. Boundaries closer than 4 s merge. Above the keyframe cap, the weakest boundaries merge first.
  3. `_decode_frames_at` decodes one full-size frame per scene. The worker holds every decoded frame through the picture-search encode, the face scan (when faces are on) and the JPEG encode.
- **Keyframe cap.** `MAX_VIDEO_KEYFRAMES` is 40. `EVERMATTER_MAX_VIDEO_KEYFRAMES` overrides it for both samplers, with no bound on the commit hold.
- **Frames.** Each frame is `<video>.frames/scene-NNN-t<ms>ms.jpg` with a page that holds `parent_media`, `frame_ts` and the video's content hash (`governance_companion.parent_sha256`). The name holds the scene's index and time. Code reads only the time back (`parse_frame_ts`). The image path OCRs the page. The video owns one picture vector per scene, at the frame's time.
- **Commit hold.** The frame set commits in one batch under the vault boundary. `keep-derivation-out-of-media-holds` measured that hold growing faster than the frame count. It names a linear recheck schedule as a separate follow-up, which has no change yet.
- **Replacement.** On a vault that is not exact-v4, `commit_scene_frames` clears the stored set and then writes the new set, in one hold.
  - `clear_scene_frames` unlinks the files. Nothing goes to the trash.
  - A batch failure after the clear soft-fails to an empty result, so the video keeps no frames.
  - On an exact-v4 vault the commit refuses ("requires a removal successor").
- **Backfill.** `backfill-media` skips a video with any stored frame (`_scenes_done`), and it is the only reader of that check. A store-mode vault has no `backfill-media` (`vault_store/cli_fence.py`). The `reprocess` operation re-extracts the transcript only.
- **Search.** `find_candidates.collapse_frame_children` maps each frame candidate onto its video before fusion, in every lane. The hit carries `scene_frame` and `scene_match_at`. A speech match or a picture match attaches the nearest stored frame (`scene_frames.nearest_frame`). Its `scene_match_at` then names that frame's time, not the match's.
- **Next action.** `read_next_action._media_view_move` gives the first viewable hit `read_media(media="video", path=…)` with no window. Its `say` tells the agent to call another hit by its `media_file`. `read_media` accepts a window (`start_sec` and `end_sec`), which returns the frames that start inside it, or `at_sec`, which returns the one frame on screen at that time. It returns no transcript text.
- **Settings.** `mode.int_setting` reads `EVERMATTER_<NAME>`, then the install's configuration file, then the default. `EVERMATTER_VIDEO_SCENE_THRESHOLD` and `EVERMATTER_VIDEO_SCENE_MIN_SECS` are environment-only. The histogram threshold is a constant.
- **Cloud.** A Cloud cell makes no scene frames. `cloud-video-frame-reads` keeps persistent scene-frame generation off, and the settings an operator may pass to a cell (`cellctl` `MODEL_ENV_KEYS`) hold no scene setting.

**Serving paths.** The code selects one of three paths for a vault:
- **Exact-v4 catalog.** `projection_runtime.load_active_projection_runtime` serves search from the governed catalog when all of these hold:
  - external custody is configured;
  - custody records the vault as enrolled;
  - the governance store is schema v4;
  - the process environment matches a certified model profile.
- **Store mode.** `vault_store.mode.store_mode_active` is true when the vault state manifest records the vault store and the store's mode row says `store`. Pages live in the collection store, and frame JPEGs stay on disk. The `backfill-media` command refuses such a vault (`vault_store/cli_fence.py`).
- **File mode.** Every other vault.

Three facts follow for an exact-v4 vault:
- `projection_timing.model_runtime_profile_from_environment` certifies two profiles, and both set `EVERMATTER_DISABLE_CLIP=1`. Any other environment on an enrolled vault refuses search.
- The service's picture-search step returns at once when CLIP is disabled (`media_worker._run_clip`). So a served exact-v4 vault detects no scenes in its service. Its frames can come only from a process with another environment, such as an offline backfill.
- The catalog holds at most 40 picture samples for one item (`projected_retrieval.MAX_PROJECTED_CLIP_SAMPLES_PER_VARIANT`).

**What each path gets from this change:**

| Part | File mode | Store mode | Exact-v4 | Cloud cell |
|---|---|---|---|---|
| Windowed next action (D1) | yes | yes | yes | yes, where the cell serves video reads |
| Spoken lines (D2) | yes | yes | yes, through the same release gate | no: its read keeps its own contract |
| Settings (D3) | yes | yes | yes | no effect: no scene frames |
| Budget above 40 (D4) | yes | yes | no: the catalog's capacity is 40 | no effect |
| Bounded frame batches (D5) | yes | yes; after a failed batch or a stopped replacement, `redetect-scenes` completes the set, because store mode has no `backfill-media` | no: one batch, as today | no effect |
| Re-detection (D6) | yes | yes | refused: it needs a removal successor | no effect |

**Capabilities.** `video-frames` owns the `read_media` video read, so D1 and D2 change that capability. D3 to D6 and D8 change `video-scene-frames`.

**Load target:** 20,000 pages and 100,000 visual rows (`add-face-search` design). **Latency bars** (`src/evermatter/request_latency_contract.json`): `governed-hybrid` 200 ms p95 is established. The `governed-stage-clip` and `governed-stage-hydration` rows are diagnostic.

**Sources consulted, by problem:**
- What an agent needs in front of it: Anthropic, "Effective context engineering for AI agents" (2025).
- What a result offers as its next step: Anthropic, "Writing effective tools for agents" (2025).
- Deciding whether the change helps: Anthropic, "Demystifying evals for AI agents" (2026).

## Goals / Non-Goals

**Goals:**
- An agent that finds a moment sees its frames and reads its speech in one call.
- An install tunes detection in its configuration file.
- A long presentation keeps one frame per slide change, up to a ceiling, and no frame commit holds the vault longer than today's.
- The owner can re-detect a stored video without losing a frame page that anything links to.

**Non-goals:**
- Default-on, a new detector or a new decoding dependency.
- Text copied into vault pages, or slide text joined into the index.
- Scene frames in a Cloud cell.
- Frame-set replacement and a budget above 40 on an exact-v4 vault.

## Decisions

### Ships first: needs no gate

**D1. A video hit opens at its moment.**
- When a video hit carries a matched time, its next action's `read_media` call adds a window. The window runs 15 s on each side of that time, with `max_frames` 4.
- The matched time is `transcript_match_at`, else `clip_match_at`, else `scene_match_at`.
  - The first two always name the match's own time.
  - `scene_match_at` names the match's own time only on a frame match. On a speech or picture match it names the nearest stored frame, which can lie half a scene away.
  - Speech comes first, so D2's lines hold the matched words. A hit that matched a frame and speech centers on the speech. Its `scene_frame` still names the matched frame.
- `start_sec` is never below 0. The server already clamps `end_sec` to the video's length.
- The move reads the time with the inverse of `find_types._format_timestamp`, kept beside it. The hit gains no field.
- The move keeps the video kind of `read_media`. A Cloud cell does not serve the image kind.
- Only the first viewable hit gets the call. Its `say` tells the agent to give another video hit the same window around that hit's matched time. The text stays within its 240-character bound with every surface's tool names.
- A hit without a matched time keeps today's call.
- **Unknown length.** A hit does not carry the video's length; the read takes it from the container when it runs (`frame_decode.Timeline.duration_sec`). On a video of unknown length the windowed call fails with `NO_DECODABLE_FRAMES`, and its message names the retry without `start_sec`/`end_sec`. Such a video costs one extra call, and its moment comes without spoken lines; every other video saves the whole-video read.
- **A held picture.** A window in which no new picture starts, as when a slide stays on screen, holds no frame. The read fails with `NO_FRAME_IN_WINDOW`, and its message names the `at_sec` call for the picture. When the transcript has lines there, the read returns them with that message instead of failing (D2). A Cloud cell refuses `at_sec` today, so a Cloud reader has to ask for a window that starts earlier; this change does not alter that.
- The move applies to every video hit with a matched time, with scene frames on or off.

**D2. A windowed video read returns the spoken lines.**
- A `read_media` video read with `start_sec` or `end_sec` adds `spoken` to its metadata block: the timed transcript lines of the video's page in the window, each with its time and speaker.
- **No line, no claim.** `spoken` is there only when at least one line comes. The answer gives no reason when none comes: the page can be unread, untimed, silent, damaged or withheld, and a reason would tell a reader below full release that a transcript exists.
- **One fixed sentence.** Outside a Cloud cell, every answer to a windowed read carries `about_spoken`; a read that fails names its failure and says nothing about words. It says that the lines come from the transcript in the transcript's own times, that no line does not mean that nobody speaks, and that the video's page, if there is one that the reader can open, shows the state of the transcript. The sentence is the same for every reader and every video, so it discloses nothing. It stands in the answer because the text of `read_media` does not describe this field, and an agent reads the answer in any case.
- **Selection.** The read takes the lines whose stored time lies in the window, the start included and the end not. The last line that starts before the window comes too, marked `before_window`, because it can still be in progress. Only the start of a line is stored, so nobody can tell whether it has ended.
- **A long earlier line.** A supplied transcript can have one time per speaker turn or chapter, and then the window's words lie somewhere inside that line. An earlier line above 500 characters therefore comes without its text. `read_with` names the page read that holds that line; on a page that is read in windows it opens the window at the line.
- **Length.** The lines take at most as many characters of the reply, times and names included, as one window of the page's own reader. That only stops a window of hours. `spoken_truncated` says that more of the window's text exists than the answer holds: the limit cut it, or a part page is missing. The limit cuts between lines: `spoken_next_sec` is the time of the first line that is left out, and a read from there gives that line whole. Two cases have no such time. The window's first line can be longer than one read: then its start comes with `read_with`, the call that reads the page from that line on, through the lines after it. More lines than fit can carry the one time at which the window starts: then `read_with` stands beside them. A window that starts after a missing part gets no line, because nobody can tell which line came last.
- **Order.** The selection follows the order of the page. The extraction writes lines in time order. In a supplied transcript whose times run backwards it can miss a line.
- **Parsing.** Selection by time is new code: `_window_extracted_text` windows by character offset. It parses lines with `semantic_segments.TIMED_LINE_RE` and `ts_from_match`, and adds no second pattern. `speaker_names.timed_spans` drops the last line and unlabelled lines, so the read does not use it as is. The line `(no speech detected)`, which the extraction writes for a silent recording, is no speech and does not come.
- **Source.** The read takes the stored extracted text of the video's own page, with its part pages (`extraction_parts`). It uses the page reader that `read_memory` uses, so it works in file mode and in store mode. It reads no frame page.
- **Release.** The read returns lines only when `egress.release_level_for` gives the reader full release of that page.
  - It removes the spans that `egress.carrier_spans_for_caller` withholds, and it records the release as a page read does.
  - An excerpt-level reader gets no lines. That level serves 600 characters from the page's start (`egress.page_text_bound`), and a time window would exceed it.
- **Clock.** Frames count from the start of the file. Evermatter's own speech reader joins the sound samples, so its times count from the first sound and run early after a hole in the sound. Subtitles and transcripts that somebody supplied normally count from the start of the file, and nothing on the page proves it.
  - The read therefore converts no time. It selects and shows the stored times, and the fixed sentence says that they can differ from the times of the pictures.
  - **Accepted loss.** When the sound of a recording starts late or has a hole, a transcript that Evermatter made gives a window words that are heard later than its pictures, by the length of the gap. How many recordings have such a gap is not measured. With one unbroken sound track from the start of the file, the times agree.
  - The repair belongs in the speech reader, which can store times on the clock of the file. That is a separate change, and this one does not wait for it.
- **Failures.** The lines come beside the frames of the window, or with `NO_FRAME_IN_WINDOW` (D1). Every other failure of the read stays as it is, without lines. A read with `at_sec` returns its one frame and no lines.
- **Why here.** The read concerns one item: the video and its page. It needs no rule about a frame page that inherits its video's release.
- **Cost.** The read adds one read of the page at the line before the window, one or a few more from the window's start until the limit is reached, one read per part page it needs, and a line scan. Task 2.5 measures the call before and after. Until then the cost is unmeasured.
- **Cloud.** A Cloud cell's video read is unchanged. Its frame read has its own release contract, and speech in a Cloud cell has its own change.
- A read without a window is unchanged. The read writes nothing to the vault.

**D3. Detection thresholds are configuration.**
- Settings: `video_scene_threshold`, `video_scene_hist_threshold` and `video_scene_min_secs`.
- Each is read as `EVERMATTER_<NAME>`, then from the install's configuration file (`mode.read_config`), then from its default. A float reader sits beside `mode.int_setting`.
- The two existing environment names keep working, because they already have this form.
- A value that does not parse, or that is outside its valid range, reads as the default.
- A changed setting applies to videos processed after the change. A stored video changes only through D6.
- One value holds for the whole install. Whether an owner needs values per source or per collection is an open question.

### Ships when the gate passes

The gate (D7) sets the frame limit that D4 needs. D1 to D3 and D8 need no gate, so they ship first.

**D4. The scene budget follows the video's length.**
- The keyframe cap is today's effective cap: 40 (`MAX_VIDEO_KEYFRAMES`), or `EVERMATTER_MAX_VIDEO_KEYFRAMES` when an install sets it.
- Scene budget = max(keyframe cap, min(ceiling, minutes × `video_scene_frames_per_minute`)), rounded up. The limit bounds only the length term, so an override above the limit keeps today's budget.
- `video_scene_frames_per_minute` defaults to 2. `video_scene_max_frames`, the ceiling, defaults to the keyframe cap. So a default install keeps today's budget.
- The budget never drops below today's. At the default density, a video of 20 minutes or less keeps the keyframe cap.
- **Limit.** The ceiling's valid range is any positive whole number, and a ceiling above the built-in frame limit reads as the limit.
  - The gate sets the limit to the largest candidate of 80, 120, 160 and 240 that passes.
  - If no candidate passes, the limit is 40, and this decision changes nothing.
- **Why a limit.** Each frame adds a page, an OCR run and a picture-search encode, and a face scan when faces are on. Each video hit's hydration lists the video's frames folder (`nearest_frame`), so it grows with the frames per video. The limit bounds these costs per video.
- **Exact-v4.** On a vault with a schema v4 governance store, the budget never exceeds `MAX_PROJECTED_CLIP_SAMPLES_PER_VARIANT`. Above it the catalog refuses the video's picture samples.
- The uniform sampler's sample times, its cap and the candidate thinning are unchanged. D8 changes the time its frames name. Up to one hour, the thinning stays at or below the minimum scene length.

**D5. Frames commit in bounded batches.**
- Outside an exact-v4 vault, the worker commits a video's frames in batches of at most 40, today's default keyframe cap. Each batch takes its own hold of the vault boundary. A foreground save then waits behind at most one batch.
- **Add, never clear.** When stored frames name the video's current bytes (`governance_companion.parent_sha256`), a commit adds a frame for each picture-vector time that no stored frame has. It removes no stored frame of those bytes. Only D6 removes one.
- **Changed bytes.** Frames that name other bytes belong to a changed video. The worker removes them, with their index rows, in holds of at most 40 removals, before the first new batch. A stop part way leaves frames of other bytes, so the next run clears the rest first.
- **Frames without a hash.** Frame pages written before frames recorded the video hash carry no `parent_sha256`. Every job counts such a frame as a frame of the current bytes and never removes it as a replacement.
  - No job can tell new bytes from a touch, a move or a restart: `MediaJob` records no changed-bytes marker, and every path queues the same job. So the rule needs no marker.
  - Every new frame carries the hash: `prepare_scene_frames` passes it with each frame (`scene_frames.py`), and `preserve._render_sidecar` refuses a partial scene binding. A frame without a hash therefore predates the hash.
  - Trade-off: a replaced video whose frames predate the hash keeps them, and hits may attach them, until the owner re-detects it. D6 then trashes the unmatched, unlinked ones. No owner edit is lost.
- **One time list.** The worker stores a video's picture vectors before its first frame batch, as `_run_clip` does today. The frames then follow the stored vector times.
- Times compare in milliseconds: `frame_timestamp_ms` of each vector time against the time in each frame name.
- Outside exact-v4, a batch passes no picture samples to `prepare_scene_frames`, which requires them to match the frames it writes.
- An exact-v4 vault commits one batch. Its budget stays at 40, and its catalog binds the video's picture samples to the whole set in one successor.
- **Why batches, not the linear follow-up.** `keep-derivation-out-of-media-holds` set batches aside because they give up the one rollback set of an exact-v4 catalog successor. That reason does not hold outside exact-v4. Batches also bound today's `EVERMATTER_MAX_VIDEO_KEYFRAMES` override.
- **Completeness.** A failed batch or a stop between batches leaves a partial set. The stored frames stay, because a commit never clears frames of the same bytes.
  - A video counts as done only when it has picture vectors and each vector time (`ClipIndex.frame_timestamps`) has a stored frame. A video with frames and no vectors is not done.
  - **Lost vectors are rebuilt, not detected.** When frames of the current bytes exist and the video has no picture vectors, the job decodes the stored frame times (`_decode_frames_at`), encodes them and stores them as the vectors. It detects nothing and writes no frame. The startup scan (`has_frames`, `media_worker.py`) queues exactly this job after a picture index is lost or purged, and D3's rule that only re-detection changes a stored video holds.
  - **Completion detects nothing.** When frames of the current bytes exist, completion reads the stored vector times, decodes the times without a frame (`_decode_frames_at`) and commits them by the add rule. It keeps the stored vectors. A settings change since the partial commit therefore cannot leave frames at times without a vector.
  - In file mode, `backfill-media` (`_scenes_done`) completes a partial set. Today it detects again and replaces the vectors; it now does that only when no frame names the current bytes.
  - In process mode, an interrupted job returns to the queue (`MediaJobStore.recover_interrupted`) and completes the set the same way.
  - In store mode, a failed batch or a stopped replacement has no automatic completion. `media.process` without a path, where the store fence sends `backfill-media` users, does not complete it: `reconcile_media` reads neither picture vectors nor frames.
  - The owner runs `redetect-scenes` (D6). It finishes a replacement and adds the missing frames. At unchanged settings every stored time is detected again, so it trashes nothing; after a settings change it trashes unmatched, unlinked frames.
  - A frame that a moved page's claim skips (`drop_reserved`) leaves its time without a frame. Each `backfill-media` run then decodes that one time and adds nothing.
- **Decoding.** The worker decodes representative frames in batches of 8. Each batch passes the picture-search encode, the face scan and the JPEG encode, and then the worker releases it. `prepare_scene_frames` takes the encoded JPEGs. Only JPEG bytes and vectors grow with the frame count.

**D6. Owner re-detection.**
- The media command gains the operation `redetect-scenes` for 1 to 32 named videos. It is a `change_media` mutation, authorised as `reprocess` is. Every surface that serves the media command serves it, in file mode and in store mode.
- The operation refuses, with the reason, when scene frames or the picture-search step are off.
- The operation queues one media job per video and returns the job ids. The `status` operation reports each job.
- A stored frame matches a detected scene when its time equals the scene's frame time. The job compares times, not names, because a name holds the scene's index and one new early slide shifts every later index.
- The job runs these steps:
  1. Run the metrics pass and `detect_scenes` with the current settings and budget. Hold no boundary.
  2. If any stored frame names other bytes of the video (`governance_companion.parent_sha256`), remove those frames by D5's changed-bytes rule and report `replaced`. This finishes a stopped replacement, also in inline store mode.
  3. If the stored times equal the detected times, write nothing and report `unchanged`.
  4. Run the picture-search step with the detected scenes, as a new upload does. It replaces the video's picture vectors, and the job commits the frames itself.
  5. Commit the missing frames by D5's add rule, in D5's batches. Queue OCR for each new frame.
  6. After every new frame commits, move each unmatched stored frame and its page to the vault trash, at most 40 per hold. Skip a frame that another page links to.
  7. Queue the re-embed of the video's page. Report the frames kept, added and trashed, and name each linked frame it skipped.
- **Names.** A kept frame keeps its name and its page, with any owner edits. A new frame takes its scene's index in the new detection. Its time differs from every stored time, so its name is new. A folder listing by name may then leave time order, and code orders frames by time.
- **Trash.** The job moves a removed frame and its page to the trash that `delete_file` uses, so the page, with any owner edits, stays readable there.
  - Recovery cannot put a frame back: `recover_from_trash` refuses Evidence destinations as append-only, and this change keeps that guard.
  - Re-detection at the earlier settings regenerates the removed frames, without their owner edits.
  - `delete_file` also refuses Evidence trees. A frame is derived from its video, and today's re-processing already removes frames, so the job does not stop there.
- **Failure.** Step 6 runs only after every batch of step 5 commits. A failed batch removes no stored frame. The job reports the failure and does not report done.
- **Crash.** In process mode, an interrupted job returns to the queue. Its next run keeps the frames it added, adds the rest and then trashes the unmatched ones. In inline mode the queue is in memory, so the owner runs the operation again. No stop removes a frame before every detected time has one.
- **Busy boundary.** A job that cannot take the vault boundary retries later. It does not report done while an unmatched frame remains.
- **Exact-v4.** The operation refuses an exact-v4 vault before it queues a job, with the reason.
  - `prepare_scene_frames` requires the picture samples to match the frames it writes, so an added subset cannot publish.
  - Removal needs one successor that binds the page removals, the graph deletion and the new set. `prepare_planned_markdown_batch` passes no removals.
  - Re-detection on exact-v4 gets its own change when a certified profile runs the picture-search step.
- **No preview.** An unchanged video gets no write, a linked frame stays, and a removed page stays readable in the trash. A preview would decode each video twice for no further protection.
- `backfill-media` keeps its role in file mode: it completes a video whose frame set is incomplete and skips the rest. It never trashes a frame.

**D7. Proving sets, key and gate.**
- **Sets** (private, outside the repository):
  - long slide presentations, split before any run into a tuning part and a held-out part;
  - ordinary video: phone clips, talking heads, screen recordings with motion.
- **Key.** An evaluator lane keys slide changes from raw frames. It does not see the detector's output.
  - The lane keys seeded windows, not whole videos: 5 windows of 2 minutes per video, drawn before any run.
  - It reads one frame per 2 seconds, so the key holds 300 frames per video. A set of 20 videos holds 6,000 frames.
  - The minimum scene length is 4 s, so each scene that detection can keep appears in at least one sample.
  - A whole video would hold up to 3,600 frames per hour at one per second, and the removal of repeated frames has no proven bound.
  - The lane runs on the subscription, with no metered spend. The key is fixed before any run.
- **Measures per video, inside the keyed windows:**
  - I-frame candidates per minute, and the keyed changes that no candidate reaches;
  - slide-change recall at ceilings of 40, 80, 120, 160 and 240, from detection alone;
  - precision: kept frames that match no keyed change, and duplicates of one slide.
- **Measures per run:**
  - the longest boundary hold that a frame commit, a changed-video replacement or a re-detection takes, at each candidate limit;
  - peak worker memory;
  - worker CPU per video hour: detection, picture-search encode, OCR, page indexing, and face scans when faces are on;
  - frames per minute on the ordinary set.
- **Search cases.** An evaluator lane keys questions from slide text, from speech and from both, with a non-video control set. Each case-by-case difference is reported with its interval.
- **Baseline.** Task group 1 runs every measure on the current code. It also records each "both" question that misses where its slide form and its speech form hit.
- **Gate for a candidate limit.** One run on the held-out part decides. All of these must hold:
  - recall at the candidate exceeds recall at 40, with the interval's lower bound above zero;
  - precision does not fall by more than 0.05;
  - no hold writes or removes more than 40 frames, and the median longest hold at the candidate is at most twice the median 40-frame commit hold, over 5 interleaved runs. Holds of equal work vary widely between runs on one instrument, so the bound allows for noise and still catches a hold that grows with the frame count;
  - peak worker memory stays at or below the baseline's at 40 frames;
  - no search case, the control set included, regresses without a matching gain;
  - `governed-hybrid` passes at the candidate under Scale's latency proof.
- The ordinary set's frames per minute and the CPU per video hour are reported, not gated. The budget formula already bounds frames per minute, and the user note states the cost.

**D8. A keyframe shows the time it names.** This decision needs no gate, so it ships first with D3.
- Every sampler reads a keyframe through one helper, `embeddings._keyframe_at`. It returns the keyframe at or before a time.
- **Trimmed clips.** A clip trimmed without re-encoding keeps its first keyframe before the cut, and no player shows it. A read there returns the first shown frame, under that frame's own time.
- **Seek.** The helper rounds the time to a whole timestamp. Truncation fails: a keyframe's own time divided by the time base can fall just under its whole timestamp, and the seek then lands on the keyframe before. Scene mode always asks for a keyframe's own time, so a scene could store the picture of the scene before it.
- **Slack.** The helper allows 1 ms, because a stored frame names its time in whole milliseconds. D5 rebuilds lost vectors and completes a partial set from those stored times, so the read by a stored time must return the same picture.
- **Landing on a neighbour.** A seek can land beside the wanted keyframe: after it in a transport stream, which has no index, or before it in a trimmed clip with reordered frames.
  - Scene detection and the face scan ask for a keyframe's own time, so they check the time they got. On a miss they walk the packets from the landing, or from 1 s and 10 s earlier, to the last keyframe at or before the time, and decode onward from its packet.
  - It walks packets, not frames, because a decoder that skips the other frames can return keyframes out of order.
  - The uniform sampler asks for times between keyframes. It takes an early landing, at one seek and one decode per time, because a walk would read the rest of a long keyframe interval for each of them. Only a late landing starts it earlier. So a sample just after a keyframe of a trimmed clip with reordered frames can still show the interval before it.
  - If no frame shows at or before the time, the read skips it, as a failed decode does today.
- **Clock.** Every sampler counts from the start of the file, as a player does. A transcript can count from another moment, as D2 says. Until now the samplers used raw container time, so a recording whose timestamps start late had times outside its own length, and D1's window would have failed there. The start of the video stream is the wrong origin: a clip cut without re-encoding can carry sound for seconds before its first picture, and its pictures would then run ahead of its speech.
- **Uniform sampler.** Each frame names its own decoded time, not the sample time. Samples that land on one keyframe yield one frame, because the picture index holds one row per video and time.
- **Default installs change.** With scene frames off, a video processed after this change gets the times of its decoded frames. The picture vectors and find results therefore differ from the earlier ones only where the earlier times or pictures were wrong. The delta modifies the requirement that promised byte-identical rows.
- **Stored data.** Nothing is re-processed by this change. Until D5 ships, processing a video again replaces its frames and vectors and so repairs them. After D5, only re-detection can, so task 4.1a settles that repair before D5 is built.
- **Faces.** An owner's "not this person" mark names a face by its frame time, within 1 ms. When a video indexed by the uniform sampler is processed again, its frame times move, and such a mark on that video no longer matches. Face search is off unless an owner turns it on, and its release to users has not happened, so no mark is migrated.

**Withdrawn decisions.**
- **Slide text joined into the video's segment chunks.** Reasons:
  - The joined text depends on each frame page's membership, which the code evaluates at read time (`membership.py`). A policy edit re-indexes nothing, so the stored text fails open.
  - Segment chunks exist only with `EVERMATTER_SEMANTIC_SEGMENTS` (`embeddings._chunks_for_page`), and they feed the vector lane only. The lexical lanes read page text. The exact-v4 catalog measures projection text (`catalog_publication._target_vector_measurements`).
  - Search already maps frame matches and speech matches onto one video hit. The loss on a split query is unmeasured.
  - The baseline measures it. A join gets its own change only if "both" questions miss.
- **Spoken lines on a frame page read.** D2 serves the lines from the video's own page under that page's release. A frame read needs the video's release decided for a reader of another item.

**Scale.**
- Each frame is one page in full text, embeddings, the lexical catalogue and admission, and one visual row. A long video adds at most the limit of each, plus the linked frames that re-detection keeps.
- **Frame pages count against the page target like any page.** Nothing caps them across the vault. At the default density, each video hour of slides adds up to 120 pages within the ceiling, so 100 hours can add 12,000. An install that raises the ceiling accepts that cost, and the user note states it.
- **Latency proof.** The build runs these before and after, on a generated vault at the load target where half the pages are frame pages at the candidate limit:
  - `governed-hybrid`, which gates;
  - `governed-stage-clip`, with the videos' visual rows, reported as a diagnostic;
  - `governed-stage-hydration`, on a result page of video hits, reported as a diagnostic. `nearest_frame` lists a video's frames folder for each such hit, so this cost grows with the limit.
- **Candidate pools.** The lexical lanes fetch three times the candidate depth before `collapse_frame_children` runs. Many frames of one video can take those places. The control set measures the effect.
- **Face scans** grow with the frame count when faces are on. The limit bounds them, and task 5.4 adds the cost to `add-face-search`'s estimate.

## Risks / Trade-offs

- **The gate may admit a low limit, or none.** Mitigation: the baseline reports recall at each ceiling, and the I-frame candidates show how much recall no budget can reach.
- **Frame pages crowd the page target.** Nothing enforces a share. Mitigation: the default ceiling keeps today's budget, the user note states pages per video hour, and the latency proof covers a vault whose pages are half frames.
- **A threshold set low fragments ordinary video.** Mitigation: the minimum scene length and the budget bound the frames per minute.
- **A partial frame set.** A failed batch or a stopped replacement leaves one until a re-run, `backfill-media` in file mode, or `redetect-scenes` in store mode completes it. A store-mode vault does not complete one on its own. Search still works on the frames that committed.
- **Re-detection trashes frame pages, and recovery cannot restore them into Evidence.** Mitigation: a linked frame stays, a trashed page stays readable, re-detection at the earlier settings regenerates the frames, and an unchanged video is left alone.
- **The spoken lines are a new release of page text.** Mitigation: one gate (`release_level_for`), full release only, the page read's receipt, and a review of D2 as a release surface.
- **A window centered on speech can miss a matched frame.** Mitigation: the hit's `scene_frame` still names that frame, and the agent can read it or widen the window.

## Migration Plan

No migration. The defaults keep today's detection, budget and hit fields. Commits in batches change no stored data. A stored video changes only when the owner runs D6. Rollback: set the ceiling to the keyframe cap, re-detect, and revert the next action's window.

## Open Questions

- **For the owner: tuning per client.** This design gives one detection setting per install. Is tuning per client wanted beyond that? "Client" can mean a customer, a vault, a source or a collection. Until the owner answers, the design keeps one value per install.
- **Frames stored before D8 (task 4.1a, settled before D5 is built).** Such a frame can hold the picture of a neighbouring keyframe, and its OCR text and picture vector come from that picture. D5 keeps every frame of the current bytes, and D6 matches stored frames by time, so both would keep the wrong picture. D6's `unchanged` answer would then be wrong. A recording that starts late also holds frames named in raw container time. The decision covers how re-detection finds such a frame, such as by a comparison of the stored picture with a fresh decode, and how it replaces the picture, the text and the vector.
- These wait for their own changes: default-on, a higher default ceiling, the linear frame commit, re-detection on exact-v4, scene frames in a Cloud cell, and an index join if the baseline shows a miss.
