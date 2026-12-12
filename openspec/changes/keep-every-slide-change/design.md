## Context

**What exists (`video-scene-frames`, behind `EVERMATTER_VIDEO_SCENE_FRAMES`):**
- **Detection.** `embeddings.embed_video_scenes` runs in the media worker's picture-search step (`media_worker._run_clip`):
  1. `_iter_iframe_metrics` decodes I-frames at 64×64 grayscale, thinned to one per `max(2, duration/900)` seconds.
  2. `detect_scenes` cuts a boundary when the average-hash distance exceeds 10 of 64 bits or the histogram distance exceeds 0.35. Boundaries closer than 4 s merge. Above the keyframe cap, the weakest boundaries merge first.
  3. `_decode_frames_at` decodes one full-size frame per scene. The worker holds every decoded frame through the picture-search encode, the face scan (when faces are on) and the JPEG encode.
- **Keyframe cap.** `MAX_VIDEO_KEYFRAMES` is 40. `EVERMATTER_MAX_VIDEO_KEYFRAMES` overrides it for both samplers, with no bound on the commit hold.
- **Frames.** Each frame is `<video>.frames/scene-NNN-t<ms>ms.jpg` with a page that holds `parent_media` and `frame_ts`. The name follows from the scene's index and time. The image path OCRs the page. A frame has no picture-search row of its own: the video owns one vector per scene, at the frame's time.
- **Commit hold.** The frame set commits in one batch under the vault boundary. `keep-derivation-out-of-media-holds` measured that hold growing faster than the frame count. It names a linear recheck schedule as a separate follow-up. That follow-up has no change yet.
- **Replacement.** On a vault that is not exact-v4, `commit_scene_frames` clears the stored set and then writes the new set, in one hold. On an exact-v4 vault it refuses ("requires a removal successor"). `backfill-media` skips a video with frames (`_scenes_done`). The `reprocess` operation re-extracts the transcript only.
- **Search.** `find_candidates.collapse_frame_children` maps each frame candidate onto its video before fusion, in every lane. The hit carries `scene_frame` and `scene_match_at`. A speech match or a picture match attaches the nearest stored frame (`find.py`).
- **Next action.** A video hit gets `read_media(media="video", path=…)` with no window (`read_next_action._viewable`). `read_media` accepts `start_sec` and `end_sec`, and returns frames with their times. It returns no transcript text.
- **Settings.** `mode.int_setting` reads `EVERMATTER_<NAME>`, then the install's configuration file, then the default. `EVERMATTER_VIDEO_SCENE_THRESHOLD` and `EVERMATTER_VIDEO_SCENE_MIN_SECS` are environment-only. The histogram threshold is a constant.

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

| Part | File mode | Store mode | Exact-v4 |
|---|---|---|---|
| Windowed next action (D1) | yes | yes | yes |
| Spoken lines (D2) | yes | yes | yes, through the same release gate, with one exact-v4 test |
| Settings (D3) | yes | yes | yes |
| Budget above 40 (D4) | yes | yes | no: the catalog's capacity is 40 |
| Re-detection (D5) | yes | yes | refused: it needs a removal successor |

A Cloud cell's video read keeps its own contract (`cloud-video-frame-reads`) and returns frames only.

**Capabilities.** `video-frames` owns the `read_media` video read, so D1 and D2 change that capability. D3 to D5 change `video-scene-frames`.

**Load target:** 20,000 pages and 100,000 visual rows (`add-face-search` design). **Latency bars** (`src/evermatter/request_latency_contract.json`): `governed-hybrid` 200 ms p95, `governed-stage-clip` 10 ms p95, `governed-stage-hydration` 8 ms p95.

**Sources consulted, by problem:**
- What an agent needs in front of it: Anthropic, "Effective context engineering for AI agents" (2025).
- What a result offers as its next step: Anthropic, "Writing effective tools for agents" (2025).
- Deciding whether the change helps: Anthropic, "Demystifying evals for AI agents" (2026).

## Goals / Non-Goals

**Goals:**
- An agent that finds a moment sees its frames and reads its speech in one call.
- An install tunes detection in its configuration file.
- A long presentation keeps one frame per slide change, up to a ceiling that does not block saves.
- The owner can re-detect a stored video.

**Non-goals:**
- Default-on, a new detector or a new decoding dependency.
- Text copied into vault pages, or slide text joined into the index.
- Per-tenant, per-collection or per-kind tuning.
- Frame-set replacement and a budget above 40 on an exact-v4 vault.

## Decisions

### Ships first

**D1. A video hit opens at its moment.**
- When a video hit carries a matched time, its next action's `read_media` call adds a window. The window runs 15 s on each side of that time, with `max_frames` 4.
- The matched time is `scene_match_at`, else `clip_match_at`, else `transcript_match_at`. The first is the time of the stored frame that the hit names, so the window shows that slide.
- `start_sec` is never below 0. The server already clamps `end_sec` to the video's length.
- The move reads the time with the inverse of `find_types._format_timestamp`, kept beside it. The hit gains no field.
- The move keeps the video kind of `read_media`. A Cloud cell does not serve the image kind.
- A hit without a matched time keeps today's call. A video of unknown length refuses a windowed read and names the retry without a window, as today.
- The move applies to every video hit with a matched time, with scene frames on or off.

**D2. A windowed video read returns the spoken lines.**
- A `read_media` video read with `start_sec` or `end_sec` adds `spoken` to its metadata block. `spoken` holds the timed transcript lines of the video's page in the window, each with its time and speaker.
- **Selection.** The read takes the lines whose time falls in the window, and the line in progress at the window's start. It returns at most 2,000 characters, and `spoken_truncated` marks a cut.
- **Source.** The read takes the stored extracted text of the video's own page, with its part pages (`extraction_parts`). It uses the page reader that `read_memory` uses, so it works in file mode and in store mode. It reads no frame page.
- **Release.** The read returns lines only when `egress.release_level_for` gives the reader full release of that page.
  - It removes the spans that `egress.carrier_spans_for_caller` withholds, and it records the release as a page read does.
  - An excerpt-level reader gets no lines. That level serves 600 characters from the page's start (`egress.page_text_bound`), and a time window would exceed it.
  - `_window_extracted_text` already windows only a page released in full.
- **States.** A window without speech returns `spoken: []`. A transcript without timed lines returns `spoken_unavailable: "untimed"`, and a page without a transcript returns `"no_transcript"`. A reader below full release gets neither field, so a withheld page reads as a missing one.
- **Why here.** The read concerns one item: the video and its page. It needs no rule about a frame page that inherits its video's release.
- **Cost.** The read adds one page read and a line scan to a call that already decodes video. The build measures the call before and after.
- **Cloud.** A Cloud cell's video read is unchanged. Its frame read has its own release contract, and speech in a Cloud cell has its own change.
- A read without a window is unchanged. The read writes nothing to the vault.

**D3. Detection thresholds are configuration.**
- Settings: `video_scene_threshold`, `video_scene_hist_threshold` and `video_scene_min_secs`.
- Each is read as `EVERMATTER_<NAME>`, then from the install's configuration file (`mode.read_config`), then from its default. A float reader sits beside `mode.int_setting`.
- The two existing environment names keep working, because they already have this form.
- A value that does not parse, or that is outside its valid range, reads as the default.
- A changed setting applies to videos processed after the change. A stored video changes only through D5.
- A Cloud cell's operator sets the values in the cell's environment. No tenant sets them.

### Ships after the linear frame commit

**D4. The scene budget follows the video's length.**
- Scene budget = min(ceiling, max(keyframe cap, minutes × `video_scene_frames_per_minute`)), rounded up.
- `video_scene_frames_per_minute` defaults to 2. `video_scene_max_frames`, the ceiling, defaults to the keyframe cap. So a default install keeps today's budget.
- The budget never drops below today's. At the default density, a video of 20 minutes or less keeps the keyframe cap.
- **Limit.** The ceiling's valid range is any positive whole number, and a ceiling above the built-in frame limit reads as the limit.
  - The gate (D6) sets the limit to the largest candidate of 80, 120, 160 and 240 that passes.
  - If no candidate passes, the limit is the keyframe cap, and this decision changes nothing.
- **Why a limit.** A frame commit holds the vault boundary, and a foreground save waits for it. A foreground save that waits too long behind a background hold is refused (`keep-derivation-out-of-media-holds`). The limit costs an owner the frames above it. Without it, a high ceiling shows up as failed saves in other tools.
- **Why the gate decides.** A linear commit still grows with the frame count.
  - That design's measurements show file syncs and write admissions that grow linearly even after the recheck fix.
  - Scaled to 240 frames, those linear costs alone approach its 40-frame hold, so a limit of 240 is unlikely to pass. A limit above the passing candidate needs frame commits in bounded batches, which are out of scope.
- **Exact-v4.** On a vault with a schema v4 governance store, the budget never exceeds `MAX_PROJECTED_CLIP_SAMPLES_PER_VARIANT`. Above it the catalog refuses the video's picture samples.
- **Memory.** The worker decodes representative frames in batches of 8. Each batch passes the picture-search encode, the face scan and the JPEG encode, and then the worker releases it. `prepare_scene_frames` takes the encoded JPEGs. Only JPEG bytes and vectors grow with the frame count.
- The uniform sampler, its cap and the candidate thinning are unchanged. Up to one hour, the thinning stays at or below the minimum scene length.

**D5. Owner re-detection.**
- The media command gains the operation `redetect-scenes` for 1 to 32 named videos. It is a `change_media` mutation, authorised as `reprocess` is. Every surface that serves the media command serves it, in file mode and in store mode.
- The operation refuses, with the reason, when scene frames or the picture-search step are off.
- The operation queues one media job per video and returns the job ids. The `status` operation reports each job.
- The job runs these steps:
  1. Run the metrics pass and `detect_scenes` with the current settings. Hold no boundary.
  2. Derive the frame names of the detected scenes and compare them with the stored names.
  3. If the names match, write nothing and report `unchanged`.
  4. Otherwise run the picture-search step with the detected scenes, as a new upload does. The step replaces the video's picture vectors. It then clears the stored frame set and commits the new set in one hold. It queues OCR for each new frame and the re-embed of the video's page.
  5. Report the frame count before and after, and name each removed frame page that another page links or that carries owner edits.
- **Same names.** The step clears the stored set before it writes the new files, so a name in both sets does not collide. Step 3 covers the case where every name matches.
- **Crash.** In the default process mode the job is durable, and an interrupted job returns to the queue (`MediaJobStore.recover_interrupted`). Its next run finds no stored set, or a different one, and writes the new set. In inline mode the queue is in memory, so the owner runs the operation again.
- **Busy boundary.** A job that cannot take the vault boundary retries later. It does not report done while the stored set is the old one.
- **Hold.** The replacement hold is the clear plus the commit, and the gate measures it at each candidate limit. If only the clear makes it fail, the clear moves to its own hold before the commit.
- **Exact-v4.** The operation refuses an exact-v4 vault before it queues a job, with the reason.
  - Replacement there needs one successor that binds the page removals, the graph deletion and the new set.
  - `prepare_planned_markdown_batch` passes no removals, and one batch cannot remove and create the same path.
  - Re-detection on exact-v4 gets its own change when a certified profile runs the picture-search step.
- **No dry run.** Step 3 makes a repeat free, and step 5 reports the effect. The baseline (D6) reports the frame counts that each candidate limit gives.
- `backfill-media` is unchanged. It fills a video without frames and skips the rest.

**D6. Proving sets, key and gate.**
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
  - slide-change recall at ceilings of 40, 80, 120, 160 and 240, from detection alone;
  - precision: kept frames that match no keyed change, and duplicates of one slide;
  - frames per minute on the ordinary set.
- **Measures per run:**
  - the frame-commit hold and the replacement hold at each candidate limit, interleaved with the 40-frame commit on the same instrument;
  - peak worker memory;
  - worker CPU per video hour: detection, picture-search encode, OCR, page indexing, and face scans when faces are on.
- **Search cases.** An evaluator lane keys questions from slide text, from speech and from both, with a non-video control set. Each case-by-case difference is reported with its interval.
- **Baseline.** Task group 1 runs every measure on the current code. It also records each "both" question that misses where its slide form and its speech form hit.
- **Gate for a candidate limit.** One run on the held-out part decides. All of these must hold:
  - recall at the candidate exceeds recall at 40, with the interval's lower bound above zero;
  - precision does not fall by more than 0.05;
  - the ordinary set's frames per minute do not exceed those of the 40-frame arm;
  - the commit hold and the replacement hold at the candidate are no longer than the baseline's 40-frame commit hold;
  - peak worker memory stays at or below the baseline's at 40 frames;
  - no search case, the control set included, regresses without a matching gain;
  - the latency proof under Scale passes at the candidate.

**Withdrawn decisions.**
- **Slide text joined into the video's segment chunks.** Reasons:
  - The joined text depends on each frame page's membership, which the code evaluates at read time (`membership.py`). A policy edit re-indexes nothing, so the stored text fails open.
  - Segment chunks exist only with `EVERMATTER_SEMANTIC_SEGMENTS` (`embeddings._chunks_for_page`), and they feed the vector lane only. The lexical lanes read page text. The exact-v4 catalog measures projection text (`catalog_publication._target_vector_measurements`).
  - Search already maps frame matches and speech matches onto one video hit. The loss on a split query is unmeasured.
  - The baseline measures it. A join gets its own change only if "both" questions miss.
- **Spoken lines on a frame page read.** D2 serves the lines from the video's own page under that page's release. A frame read needs the video's release decided for a reader of another item.

**Scale.**
- Each frame is one page in full text, embeddings, the lexical catalogue and admission, and one visual row. A long video adds at most the ceiling of each.
- **Assumption:** frame pages take at most half of the page target, which is 10,000 pages. That is 125 long videos at a limit of 80, and 41 at 240.
- **Latency proof.** The build runs these bars before and after, on a generated vault at the load target with 10,000 frame pages at the candidate limit:
  - `governed-hybrid`;
  - `governed-stage-clip`, with the videos' visual rows;
  - `governed-stage-hydration`, on a result page of video hits. `scene_frames.nearest_frame` lists a video's frames folder for each such hit, so this cost grows with the limit.
- **Candidate pools.** The lexical lanes fetch three times the candidate depth before `collapse_frame_children` runs. Many frames of one video can take those places. The control set measures the effect.
- **Face scans** grow with the frame count when faces are on. The limit bounds them, and task 5.4 adds the cost to `add-face-search`'s estimate.

## Risks / Trade-offs

- **The linear frame commit has no change yet.** Group 4 cannot start before it merges. Mitigation: groups 1 to 3 ship alone and help at today's cap.
- **The gate may admit a low limit, or none.** Mitigation: the baseline reports recall at each ceiling. The owner then sees what bounded batches would buy before anyone builds them.
- **Frame pages crowd the page target.** Mitigation: the limit, the stated share and the latency proof.
- **A threshold set low fragments ordinary video.** Mitigation: the minimum scene length, the budget and the ordinary-set gate.
- **Re-detection removes frame pages.** A page that links to a removed frame loses its target. Mitigation: an unchanged set is not replaced, and the job reports both counts.
- **The spoken lines are a new release of page text.** Mitigation: one gate (`release_level_for`), full release only, the page read's receipt, and a review of D2 as a release surface.
- **A window can miss the matched speech.** `scene_match_at` is the frame's time, near the middle of its scene. Mitigation: the hit's excerpt holds the matched text, and the agent can widen the window.

## Migration Plan

No migration. The defaults keep today's detection, budget and hit fields. A stored video changes only when the owner runs D5. Rollback: set the ceiling to the keyframe cap, re-detect, and revert the next action's window.

## Open Questions

None for this change. These wait for their own changes: default-on, a higher default ceiling, bounded frame batches, re-detection on exact-v4, and an index join if the baseline shows a miss.
