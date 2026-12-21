## Context

**What exists (`video-scene-frames`, behind `EVERMATTER_VIDEO_SCENE_FRAMES`):**
- **Detection.** `embeddings.embed_video_scenes` runs in the media worker's picture-search step (`media_worker._run_clip`):
  1. `_iter_iframe_metrics` decodes I-frames only, at 64×64 grayscale, thinned to one per `max(2, duration/900)` seconds. Detection sees no other frame, so a slide change between two I-frames shows at the next I-frame.
  2. `detect_scenes` cuts a boundary when the average-hash distance exceeds 10 of 64 bits or the histogram distance exceeds 0.35. Boundaries closer than 4 s merge. Above the keyframe cap, the weakest boundaries merge first.
  3. `_decode_frames_at` decodes one full-size frame per scene. The worker holds every decoded frame through the picture-search encode, the face scan (when faces are on) and the JPEG encode.
- **Keyframe cap.** `MAX_VIDEO_KEYFRAMES` is 40. `EVERMATTER_MAX_VIDEO_KEYFRAMES` overrides it for both samplers, with no bound on the commit hold. The owner judged 40 frames per video too few: a long video holds far more moments than 40 frames show.
- **Frames.** Each frame is `<video>.frames/scene-NNN-t<ms>ms.jpg` with a page that holds `parent_media`, `frame_ts` and the video's content hash (`governance_companion.parent_sha256`). The name holds the scene's index and time. Code reads only the time back (`parse_frame_ts`). The image path OCRs the page. The video owns one picture vector per scene, at the frame's time.
- **Commit hold.** The frame set commits in one batch under the vault boundary. `keep-derivation-out-of-media-holds` measured that hold growing faster than the frame count. It names a linear recheck schedule as a separate follow-up, which has no change yet.
- **Replacement.** On a vault that is not exact-v4, `commit_scene_frames` clears the stored set and then writes the new set, in one hold.
  - `clear_scene_frames` unlinks the files. Nothing goes to the trash.
  - A batch failure after the clear soft-fails to an empty result, so the video keeps no frames.
  - On an exact-v4 vault the commit refuses ("requires a removal successor").
- **Backfill.** `backfill-media` skips a video with any stored frame (`_scenes_done`), and it is the only reader of that check. A store-mode vault has no `backfill-media` (`vault_store/cli_fence.py`). The `reprocess` operation re-extracts the transcript only.
- **Search.** `find_candidates.collapse_frame_children` maps each frame candidate onto its video before fusion, in every lane. The hit carries `scene_frame` and `scene_match_at`. A speech match or a picture match attaches the nearest stored frame (`scene_frames.nearest_frame`). Its `scene_match_at` then names that frame's time, not the match's.
- **Next action.** `read_next_action._media_view_move` gives the first viewable hit `read_media(media="video", path=…)` with no window. Its `say` tells the agent to call another hit by its `media_file`. `read_media` accepts `start_sec` and `end_sec`, and returns frames with their times. It returns no transcript text.
- **Settings.** `mode.int_setting` reads `EVERMATTER_<NAME>`, then the install's configuration file, then the default. `EVERMATTER_VIDEO_SCENE_THRESHOLD` and `EVERMATTER_VIDEO_SCENE_MIN_SECS` are environment-only. The histogram threshold is a constant.
- **Cloud.** A Cloud cell makes no scene frames. `cloud-video-frame-reads` keeps persistent scene-frame generation off, and the settings an operator may pass to a cell (`cellctl` `MODEL_ENV_KEYS`) hold no scene setting.

**Why a moment described by its picture is not found today.** A person saves a long stream recording and asks for "the part where a red bar chart was on screen". Five faults stop that search:
- **Fusion reads ranks only.** `fusion.reciprocal_rank_fusion_weighted` gives each lane 1/(60 + rank), and a search restricted to pictures weights the picture lane by `clip_media_restricted_weight`. A video that ranks first in two text lanes beats the picture lane's first video, even with a much lower picture rank.
- **Retired tag text still votes.** Frame pages extracted before the tagger's retirement (`retire-legacy-image-annotations`) end their text with a `Tags:` line, and their `extracted_by` ends with `+tags`. That text is the picture model's own zero-shot output, stored as words. It wins the text lanes for a picture query, so the picture model's evidence counts twice for those frames. By that change's decision, the text stays stored and searchable.
- **The shown frame is the first frame that folded in.** `collapse_frame_children` keeps the first frame page that any lane maps onto the video (`frame_attribution.setdefault`), and the vector lane runs first. Picture-lane rows name the video, never a frame, so they never set it. `find` calls `scene_frames.nearest_frame` on the picture match's time only when no frame was set. The hit then shows a frame that the picture lane did not match.
  - A replay of a logged picture search confirmed the path. The replay reproduced the logged picture rank, picture time and BM25 rank. The vector lane folded in a frame page whose text matched the query weakly. The picture lane had ranked the video first at another time, and the hit showed the vector lane's frame.
- **Detection misses changes inside part of the picture.** `_iter_iframe_metrics` reduces each keyframe to one 8×8 average hash and one global histogram. A stream layout where the content fills a small box beside a camera inset changes few hash bits and little of the histogram when the box changes. Above the scene budget, those weak boundaries merge first. A stretch of minutes can then keep no frame while its content changes several times.
- **Two restorative faults.** Offload of a scene frame fails when the media store does not answer before its deadline (`StoreReadTimedOut`), because `media_worker._offload_disposition` waits only on `MEDIA_STORE_BUSY`. The startup scan looks for `parent_media` in the first 800 characters of an indexed image's page; a governance companion block can push it further down, so older frames got picture rows of their own.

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
| Budget by length and change (D4) | yes | yes | no: the catalog's capacity is 40 | no effect |
| Bounded frame batches (D5) | yes | yes; after a failed batch or a stopped replacement, `redetect-scenes` completes the set, because store mode has no `backfill-media` | no: one batch, as today | no effect |
| Re-detection (D6) | yes | yes | refused: it needs a removal successor | no effect |
| Shown frame of the picture match (D10) | yes | yes | no effect: its profiles disable the picture lane | no effect: no scene frames |
| No tag vote in a picture search (D11) | yes | yes | never applies: no picture lane | no effect: no scene frames |
| Tile rule and gap frames (D12, D13) | yes | yes | yes, within the catalog's capacity | no effect: no scene frames |
| Deeper pass on request (D15) | yes | yes | refused, as re-detection is | no effect: no scene frames |
| Offload wait and scan fix (D14) | yes | yes | yes | the same offload rule wherever offload runs |

**Capabilities.** `video-frames` owns the `read_media` video read, so D1 and D2 change that capability. D3 to D6, D8, D10, D12, D13 and D15 change `video-scene-frames`. D11 changes `search-lane-relevance`. D14's offload wait adds a requirement to `personal-original-eviction`, which owns offload to the owner's eviction store.

**Load target:** 20,000 pages and 100,000 visual rows (`add-face-search` design). **Latency bars** (`src/evermatter/request_latency_contract.json`): `governed-hybrid` 200 ms p95 is established. The `governed-stage-clip` and `governed-stage-hydration` rows are diagnostic.

**Sources consulted, by problem:**
- What an agent needs in front of it: Anthropic, "Effective context engineering for AI agents" (2025).
- What a result offers as its next step, and one operation for a deeper pass (D15): Anthropic, "Writing effective tools for agents" (2025).
- Deciding whether the change helps: Anthropic, "Demystifying evals for AI agents" (2026).
- Ranking and detection (D11 to D13). The maintainers' primary-source roster has no pick-by-problem row for rank fusion or for shot detection. Its evaluation row names the evals source above, which sets the proof: one end-to-end check on real saved video. The primary sources for the two choices are:
  - Cormack, Clarke and Büttcher, "Reciprocal rank fusion outperforms Condorcet and individual rank learning methods" (SIGIR 2009): the fusion that `fusion.py` implements, which reads ranks and ignores scores.
  - Bruch, Gai and Ingber, "An analysis of fusion functions for hybrid retrieval" (ACM TOIS, 2023): a convex combination of normalised scores against RRF, and the weight tuning it needs. D11 weighs it as the rejected option.
  - PySceneDetect's adaptive detector, which scores each frame against the rolling average of its neighbours, so steady motion does not cut scenes. D12 applies that idea per tile without the library.

## Goals / Non-Goals

**Goals:**
- An agent that finds a moment sees its frames and reads its speech in one call.
- An install tunes detection in its configuration file.
- A long or busy video keeps a frame for each change that detection finds, up to a configured ceiling, and no frame commit holds the vault longer than today's.
- An agent can ask for a deeper pass over one video or one time range, and the reply states the cost before the work runs.
- The owner can re-detect a stored video without losing a frame page that anything links to.
- A person who saved a video finds a moment in it by describing what was on screen, and the hit shows that moment's frame.

**Non-goals:**
- Default-on, a new detector, a new picture model or a new decoding dependency.
- The legacy tagger or any other generated description. The tagger stays retired, and its stored text stays searchable outside a picture search.
- A new order for searches that are not restricted to pictures.
- Text copied into vault pages, or slide text joined into the index.
- Scene frames in a Cloud cell.
- Frame-set replacement, a deeper pass and a budget above 40 on an exact-v4 vault.

## Decisions

### One release

Every decision ships in one release. D7's run can only raise the default frame density (D4); it never holds the release. If the run has not passed when the release is cut, the release ships the lower default.

### Reading a moment

**D1. A video hit opens at its moment.**
- When a video hit carries a matched time, its next action's `read_media` call adds a window. The window runs 15 s on each side of that time, with `max_frames` 4.
- The matched time is `transcript_match_at`, else `clip_match_at`, else `scene_match_at`. In a search restricted to pictures (D11's restriction), `clip_match_at` comes first.
  - The first two always name the match's own time.
  - `scene_match_at` names the shown frame's time (D10). It is the match's own time on a frame match.
  - Outside a picture search, speech comes first, so D2's lines hold the matched words. A hit that matched a frame and speech centers on the speech. Its `scene_frame` still names the matched frame.
  - In a picture search, the person described what was on screen, so the window centers on the picture match.
  - **How the move knows.** `find` computes the restriction as `media_restricted` (`find.py`). It reports the flag through a caller-owned out-parameter, as it reports `degraded_out`. `op_find` then sets `picture_search: true` on its result envelope, and `_agent_search_reply` keeps it. `_media_view_move` reads `packet.get("picture_search")`. Outside a picture search the field is absent.
  - **Wire cost.** The field adds 24 bytes to a `search_memory` reply, which is already an envelope. A direct `find` reply in a picture search changes from a bare hit list to the envelope, 34 bytes more. Both internal callers of `op_find` already read the envelope form, and the `find` description names the new case.
- `start_sec` is never below 0. The server already clamps `end_sec` to the video's length.
- The move reads the time with the inverse of `find_types._format_timestamp`, kept beside it. The hit gains no field.
- The move keeps the video kind of `read_media`. A Cloud cell does not serve the image kind.
- Only the first viewable hit gets the call. Its `say` tells the agent to give another video hit the same window around that hit's matched time. The text stays within its 240-character bound with every surface's tool names.
- A hit without a matched time keeps today's call.
- **Unknown length.** A hit does not carry the video's length; the read probes the container when it runs (`video_frames._probe_duration`). On a video of unknown length the windowed call fails with `NO_DECODABLE_FRAMES`, and its message names the retry without `start_sec`/`end_sec`. Such a video costs one extra call; every other video saves the whole-video read.
- The move applies to every video hit with a matched time, with scene frames on or off.

**D2. A windowed video read returns the spoken lines.**
- A `read_media` video read with `start_sec` or `end_sec` adds `spoken` to its metadata block. `spoken` holds the timed transcript lines of the video's page in the window, each with its time and speaker.
- **Selection.** The read takes the lines whose time falls in the window, and the line in progress at the window's start. It returns at most 2,000 characters, and `spoken_truncated` marks a cut. Selection by time is new code: `_window_extracted_text` windows by character offset. The new selection parses lines with `semantic_segments.TIMED_LINE_RE` and `ts_from_match`, and adds no second pattern. `speaker_names.timed_spans` drops the last line and unlabelled lines, so the read does not use it as is.
- **Source.** The read takes the stored extracted text of the video's own page, with its part pages (`extraction_parts`). It uses the page reader that `read_memory` uses, so it works in file mode and in store mode. It reads no frame page.
- **Release.** The read returns lines only when `egress.release_level_for` gives the reader full release of that page.
  - It removes the spans that `egress.carrier_spans_for_caller` withholds, and it records the release as a page read does.
  - An excerpt-level reader gets no lines. That level serves 600 characters from the page's start (`egress.page_text_bound`), and a time window would exceed it.
- **States, for a reader with full release:**
  - a window without speech returns `spoken: []`;
  - a transcript without timed lines returns `spoken_unavailable: "untimed"`;
  - a page whose processing has not completed returns its processing state, as `media_store.processing_status` reads it, such as `pending` or `failed`;
  - a page whose processing completed without a transcript returns `"no_transcript"`.
- A reader below full release gets neither field, whatever the page holds. The answer then does not show whether a transcript exists.
- **Why here.** The read concerns one item: the video and its page. It needs no rule about a frame page that inherits its video's release.
- **Cost.** The read adds a page read, one read per part page it needs, and a line scan. Task 2.5 measures the call before and after. Until then the cost is unmeasured.
- **Cloud.** A Cloud cell's video read is unchanged. Its frame read has its own release contract, and speech in a Cloud cell has its own change.
- A read without a window is unchanged. The read writes nothing to the vault.

**D3. Detection thresholds are configuration.**
- Settings: `video_scene_threshold`, `video_scene_hist_threshold` and `video_scene_min_secs`. D12 and D13 add `video_scene_tile_grid`, `video_scene_tile_threshold` and `video_scene_max_gap_secs`, read the same way.
- Each is read as `EVERMATTER_<NAME>`, then from the install's configuration file (`mode.read_config`), then from its default. A float reader sits beside `mode.int_setting`.
- The two existing environment names keep working, because they already have this form.
- A value that does not parse, or that is outside its valid range, reads as the default.
- A changed setting applies to videos processed after the change. A stored video changes only through D6.
- One value holds for the whole install. Whether an owner needs values per source or per collection is an open question.

### Keeping more frames

**D4. The scene budget follows the video's length and how much its picture changes.**
- Detection keeps every boundary that its rules find (D12 and the minimum scene length). The content decides the count below the budget.
- Budget = max(keyframe cap, min(`video_scene_max_frames`, minutes × `video_scene_frames_per_minute`)), rounded up. Above the budget the weakest boundaries merge, as today.
- **Keyframe cap.** It stays the floor: 40 (`MAX_VIDEO_KEYFRAMES`), or `EVERMATTER_MAX_VIDEO_KEYFRAMES` when an install sets it. A short video keeps today's budget. A cap above the ceiling raises the ceiling to it, so an override keeps its own budget.
- **Density.** `video_scene_frames_per_minute` defaults to 2 at release; D7's run raises the default to 4 or 6 when that candidate passes. Its valid range is 0.5 to 15, one frame per minimum scene length. A value outside it reads as the default.
- **Hard ceiling.** `video_scene_max_frames` bounds every frame of one video: detected scenes, gap frames (D13) and deeper-pass frames (D15). It is configuration, default 1,000, valid from 40 to 20,000. A value outside it reads as the default.
  - At 2 frames a minute, a one-hour talk keeps up to 120 detected frames. At 6, a busy three-hour stream reaches the default ceiling of 1,000.
  - An install reaches thousands by raising the ceiling, and the stated cost scales with it. An agent's deeper pass (D15) adds frames up to the ceiling.
  - A ceiling lowered below a video's stored count takes effect at the video's next re-detection, which trashes the unlinked frames beyond it (D6). Linked frames stay above the ceiling.
- **Candidates.** The metrics pass keeps one candidate per 2 s at most. Its cap becomes the larger of 900 and twice the hard ceiling, so the cap never holds a video below its ceiling. The pass already decodes every keyframe, so a higher cap adds only metrics, not decoding.
- **Cost of one frame.** This cost is why the ceiling exists, and the user note states it:
  - bytes: one JPEG, longest side at most 1,280 px at quality 80; one picture row of 512 float32 values (2 KiB); one text row of 1,024 float32 values (4 KiB) per paragraph of OCR text; one page and its lexical rows;
  - CPU: one exact decode, one picture-model encode, one OCR run, one text embedding per paragraph, the page's indexing, and a face scan when faces are on.
  - **A frame without text gets no text embedding.** Text embedding of frame pages is most of a frame's CPU and a large share of its bytes. Most frames hold no text, and their pages embed only the `extract.NO_TEXT_DETECTED` placeholder and page furniture. The frame stays findable by picture, by the lexical lanes and through its video's speech.
    - The rule: `embeddings._chunks_for_page` returns no chunk for a scene-frame page whose text under `## Extracted text`, stripped, is exactly `extract.NO_TEXT_DETECTED`. The index already treats a page without chunks and without a stored row as current.
    - Every other frame page keeps its embedding. That includes a page whose OCR words all fell under the confidence floor, which holds empty text, not the placeholder.
    - It also includes an old frame that the retired tagger touched and OCR found no text on. Its extracted text is only its `Tags: ...` line, so it keeps its embedding, and D11's rule gives those tag words no vote in a search restricted to pictures.
  - JPEG bytes and seconds depend on the video and the host. The deeper pass's reply and `status` state them from the install's own stored frames and recorded job times (D15). Task 1.5 measures them on the proving sets and keeps the numbers private.
- **Why a ceiling, not a fixed count.** The owner judged 40 frames per video too few, and how many a video needs depends on how much its picture changes. A ceiling bounds one video's pages, rows and CPU when detection misfires on noise, and the owner can raise it.
- **Exact-v4.** On a vault with a schema v4 governance store, the budget never exceeds `MAX_PROJECTED_CLIP_SAMPLES_PER_VARIANT`. Above it the catalog refuses the video's picture samples.
- The uniform sampler's sample times and its cap are unchanged. D8 changes the time its frames name.

**D5. Frames commit in bounded batches.**
- Outside an exact-v4 vault, the worker commits a video's frames in batches of at most 40, today's default keyframe cap. Each batch takes its own hold of the vault boundary. A foreground save then waits behind at most one batch.
- **Add, never clear.** When stored frames name the video's current bytes (`governance_companion.parent_sha256`), a commit adds a frame for each picture-vector time that no stored frame has. It removes no stored frame of those bytes. Only D6 removes one.
  - **A frame's picture.** A frame holds its picture while its JPEG is on disk, cached or evicted to the media store, as `originals.original_state` reads it for one shared `ArchiveReads`. Only a missing JPEG is lost. A file-mode listing asks only about a page whose JPEG the folder lacks; a failed read counts as held, and so does a page that names an object in a store this process cannot see. Store mode reads the store's JPEG records.
  - **A page whose JPEG is missing.** Such a page still holds its time, so a job or `backfill-media` adds no second frame there and trashes nothing. Routine work never trashes a page: the page is Evidence that the owner may have edited, and recovery cannot put it back.
  - `status` for the video names its frames without a picture, a count and at most 10 names, and reports `needs_redetection: true`. A frame that a finished re-detection kept, because a page links to it or its time no longer decodes (`unrepaired` in the report), no longer counts for that flag: another run would keep it again. Removing the link does not raise the flag again; `status` still names the frame. The owner's re-detection (D6) replaces such a frame under its trash and link rules, with a media store configured too: the trash step fetches nothing for a page whose JPEG is missing.
  - The page is not given a new JPEG under its name: it records the old JPEG's hash and size, and a fresh encode differs by host (D6), so a restore would rewrite an evidence page's governance fields.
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
  - The rebuild reads each stored time with D8's exact read and checks the time it lands on (`_decode_frames_at` reports it). A frame named in raw container time before D8 can lie past the video's end, and the read then lands on the last keyframe. So a stored time whose read lands more than 1 ms away, lands on a frame without a time, or raises, is a miss: it gets no vector, and its frame stays.
  - When any stored time misses, the video gets the verdict "needs re-detection" for its current bytes. The verdict is a row in its own table beside the media job store, which the worker opens in process and inline mode. The row holds the video's path and the `binary_sha256` that the video's page records, so the scan compares two stored values and never reads the video. The startup scan skips a video whose verdict names the hash on its page, and `status` reports the verdict. The job and the video's page keep their states, so a good transcript does not show failed processing. Changed bytes clear the verdict, and so does a re-detection once its frames commit. A failed re-detection keeps it.
  - A rebuild stores one vector per time. Where two frames share a time (D6), it reads that time once.
  - **Completion detects nothing.** When frames of the current bytes exist, completion reads the stored vector times, decodes the times without a frame (`_decode_frames_at`) and commits them by the add rule. It keeps the stored vectors. A settings change since the partial commit therefore cannot leave frames at times without a vector.
  - In file mode, `backfill-media` (`_scenes_done`) completes a partial set. Today it detects again and replaces the vectors; it now does that only when no frame names the current bytes.
  - In process mode, an interrupted job returns to the queue (`MediaJobStore.recover_interrupted`) and completes the set the same way.
  - In store mode, a failed batch or a stopped replacement has no automatic completion. `media.process` without a path, where the store fence sends `backfill-media` users, does not complete it: `reconcile_media` reads neither picture vectors nor frames.
  - The owner runs `redetect-scenes` (D6). It finishes a replacement and adds the missing frames. It replaces every unmarked frame, and it trashes each unlinked marked frame that the settings in force do not keep, a deeper pass's frame included.
  - A frame that a moved page's claim skips (`drop_reserved`) leaves its time without a frame. Each `backfill-media` run then decodes that one time and adds nothing.
- **Decoding.** The worker decodes representative frames in batches of 8. Each batch passes the picture-search encode, the face scan and the JPEG encode, and then the worker releases it. `prepare_scene_frames` takes the encoded JPEGs. Only JPEG bytes and vectors grow with the frame count.

**D6. Owner re-detection.**
- The media command gains the operation `redetect-scenes` for 1 to 32 named videos. It is a `change_media` mutation, authorised as `reprocess` is. Every surface that serves the media command serves it, in file mode and in store mode.
- The operation is marked destructive: it trashes unlinked frame pages, and recovery cannot put a page back into Evidence.
- The operation refuses, with the reason, when scene frames or the picture-search step are off, or when the vault's governance store cannot be read. The last refusal names the store, because the store, not the vault's catalog, is what the owner fixes.
- The operation queues one media job per video and returns the job ids. Its reply leads with one sentence that names each video queued, for one path as for several. The `status` operation reports each job.
  - A video whose job row is failed or blocked has no job that a worker claims. The operation returns that row to pending, as `retry` does. The reply carries the row's resulting state and names the row's other stages that run again, such as a failed transcription.
  - Each request carries a counter. The job reads the counter when it starts, and it ends the request, finished or failed, only while the counter still matches. While a request reads `queued`, a new request records nothing and replies with that job's id (D15, "One request per video at a time").
  - A request that finds none `queued` merges its picture stage into the video's job row. When a job of the video runs without the picture stage, that is the running job's row, and the claim's settlement can complete or fail that row, whatever stages the claim holds. So whoever settles a claim of a video then checks for a waiting request: the child or inline worker after its claim, the parent after it completes a hand-off or publishes a result, and the startup scan for a claim that a stopped worker never settled. When a request waits and no pending or running picture stage and no unsettled result carries it, the checker merges the video's picture stage into its row and returns a failed row to pending, as `retry` does.
  - The check does this at most once per request (`requeue_waiting_redetection`), so a stage that keeps failing does not loop. A failed row that fails again stays failed.
  - The check never resets a blocked row. Crash and timeout stops end blocked, and their counts are what stop a file that kills the media process or runs over its time. A blocked row keeps its block and its counts; the merged picture stage runs once the row returns, by itself or by the owner's retry.
  - **`status` derives the request's state when it reads it.** Nothing writes the queue only to make that state true. One query joins the request to its video's job row (`MediaJobStore.redetection`, and `scene_summary` for the counts).
    - `queued`: a pending or running row with the picture stage; a result still to settle; a pending or running row without it while the request's one requeue is unspent, because the settlement queues it; or a block for which `status` shows the job itself as pending (memory, a disabled engine), so the two always agree. An over-budget block shows the job as blocked, so it does not count.
    - `waiting`: everything else. `redetection_wait` gives the row's state, error and next step as `status` names them for the job, such as a stopped reprocess, a batch write to reconcile, a crash or an over-budget file. With no row, or a row that runs without the picture stage after the requeue is spent, the step is to ask for re-detection again.
    - The vault summary counts queued and waiting requests apart.
  - The operation's reply follows the same derivation. A waiting request stays stored, and the reply's first sentence says "Scene re-detection waits", with the row's error and step; a batch row carries the same `waits` text under the outcome `waiting`, and the sentence counts as queued only the videos that a job will run. The text takes the first line of the error, cut to 200 characters; `status` gives the whole error. The operation refuses nothing for this, so the request runs once the owner clears the row.
  - **Inline mode is a known limit.** `status` cannot see an inline worker's in-memory queue or retry timer, so a standing request reads `queued` there. Inline mode is not the default, and the next start's scan queues a request that it did not finish.
- A stored frame matches a detected scene when it carries `frame_clock: file`, it holds its picture (D5: on disk, cached or evicted), and its time equals the scene's frame time. The job compares times, not names, because a name holds the scene's index and one new early slide shifts every later index.
- **Frames stored before D8.** Such a frame can name the right time and hold a neighbouring keyframe's picture, with that picture's OCR text and vector, or it can be named in raw container time.
  - Every frame written after this change carries `frame_clock: file` in its page. The marker states that the frame holds the picture of the time it names.
  - The marker holds because detection drops a scene whose exact read missed, in `SceneDetection.batches`, before the vectors and frames are built from its picture. A miss is a landing more than 1 ms from the scene's frame time, a landing on a frame without a time, or a read that raises. The scene then gets neither a vector nor a frame, so no vector time lacks a frame, and the picture samples match the frames that `prepare_scene_frames` writes. In the uniform fallback a frame names its own decoded time. A decoded frame without a time would be named by its sample time or its position, so the fallback drops it as a miss too.
  - A frame without the marker never matches. Re-detection replaces it, even where its picture is right.
  - No test certifies an unmarked frame. A stored JPEG's hash differs from a fresh encode of the same keyframe when the host differs: libav's SIMD path changes the decoded pixels. A comparison of pictures would need each offloaded frame fetched and a similarity bound of its own.
  - Cost: re-detection of a video stored before this change replaces every frame. Owner edits on those frame pages move to the trash, where they stay readable, and each new frame runs OCR once. Scene frames are off by default.
  - The new frame for a time that an unmarked frame holds takes an index above the highest stored index, so its name is new. The name format stays, because the governance companion pins it. Code orders frames by time, not by name.
  - The new frame commits before step 6 trashes the old one, so no stop leaves the time without a frame. A linked old frame stays, as every linked frame does, and the report names it. Two frames then share that time until the owner moves the link. `nearest_frame` and the segment events then take the frame with the higher index, which is the new one.
  - The new frame gets its own OCR and vector through steps 4 and 5, and the trashed page takes the old text out of search.
- The job runs these steps:
  1. Run the metrics pass and `detect_scenes` with the current settings and budget. Hold no boundary.
  2. If any stored frame names other bytes of the video (`governance_companion.parent_sha256`), remove those frames by D5's changed-bytes rule and report `replaced`. This finishes a stopped replacement, also in inline store mode.
  3. If every detected scene has a matching stored frame and every stored frame matches, write nothing and report `unchanged`. Matching reads only times, markers and which JPEGs exist, so this step decodes nothing. A scene whose read misses on every run never gets a frame, so its video never reports `unchanged`: each re-detection decodes it again, rewrites the same vectors and reports nothing added or trashed.
  4. Run the picture-search step with the detected scenes, as a new upload does. It replaces the video's picture vectors, and the job commits the frames itself.
  5. Commit a frame for each detected scene without a matching stored frame, in D5's batches. Queue OCR for each new frame. D5's add rule, which adds only times without a frame, stays for the other paths.
  6. After every new frame commits, move each unmatched stored frame and its page to the vault trash, one frame per hold, and yield to waiting writes between holds. Moving a frame reads every page's links, so a hold of many frames would keep a foreground save waiting past its deadline. Skip a frame that another page links to. A deeper pass's frame gets no exemption: the settings in force decide which frames stay. A frame that the vault refuses to move stays, and the job moves the rest.
  7. Queue the re-embed of the video's page. Report the frames kept, added and trashed, and name each linked frame it skipped.
- **Names.** A kept frame keeps its name and its page, with any owner edits. A new frame at a time that no stored frame holds takes its scene's index in the new detection, and its time makes its name new. A new frame at a time that an unmarked frame holds takes an index above the highest stored index. A folder listing by name may then leave time order, and code orders frames by time.
- **Trash.** The job moves a removed frame and its page to the trash that `delete_file` uses, so the page, with any owner edits, stays readable there.
  - Both halves of a frame take one trash name. The JPEG moves first, because a page moved first takes the JPEG's companion slot and pushes the JPEG to another name.
  - Recovery cannot put a frame back: `recover_from_trash` refuses Evidence destinations as append-only, and this change keeps that guard.
  - Re-detection at the earlier settings regenerates the removed frames, without their owner edits.
  - `delete_file` also refuses Evidence trees. A frame is derived from its video, and today's re-processing already removes frames, so the job does not stop there.
- **Failure.** Step 6 runs only after every batch of step 5 commits. A failed batch removes no stored frame.
  - A job that cannot finish ends the request as `failed` with its reason, and `status` reports both. The reasons are: picture search or scene frames off, a video page no longer admitted, also when it leaves recall before step 6, a video that cannot be read or decoded, a failed batch, and frames that stayed in step 6, which the report names.
  - A busy boundary and changed video bytes leave the request waiting: the job of the new bytes runs it.
  - The startup scan queues each waiting request again. It returns its video's failed job row to pending once per request, as the settlement check does, and leaves a blocked row as it is. A row that a worker failed after the request merged into it would otherwise keep the request waiting for good. A row that `retry` leaves stays, and `status` reports the request waiting with the step that clears it.
  - The startup scan does not queue a failed request again. A new request clears the failure, and so do new video bytes, which end the verdict too, also when the stored frames name no hash.
  - A video that leaves its path drops its scene state, so no request waits for a job that cannot run.
- **Crash.** In process mode, an interrupted job returns to the queue. Its next run keeps the frames it added, adds the rest and then trashes the unmatched ones. In inline mode the queue is in memory, and the startup scan queues the waiting request again. No stop removes a frame before every detected time has one.
- **Busy boundary.** A job that cannot take the vault boundary retries later. It does not report done while an unmatched frame remains.
- **Exact-v4.** The operation refuses an exact-v4 vault before it queues a job, with the reason.
  - `prepare_scene_frames` requires the picture samples to match the frames it writes, so an added subset cannot publish.
  - Removal needs one successor that binds the page removals, the graph deletion and the new set. `prepare_planned_markdown_batch` passes no removals.
  - Re-detection on exact-v4 gets its own change when a certified profile runs the picture-search step.
- **No preview.** An unchanged video gets no write, a linked frame stays, and a removed page stays readable in the trash. A preview would decode each video twice for no further protection.
- `backfill-media` keeps its role in file mode: it completes a video whose frame set is incomplete and skips the rest. It never trashes a frame.

**D7. Proving sets, key and the default density.** The release ships a density of 2 frames per minute. D7's run raises that default to 4 or 6 when the candidate passes; it never holds the release.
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
  - slide-change recall at today's 40 frames and at densities of 2, 4 and 6 frames per minute, from detection alone;
  - precision of the detected frames: kept frames that match no keyed change, and duplicates of one slide;
  - gap frames (D13) per video, counted apart from the detected frames.
- **Measures per run:**
  - the longest boundary hold that a frame commit, a changed-video replacement or a re-detection takes, at each candidate density;
  - peak worker memory;
  - worker CPU per video hour: detection, picture-search encode, OCR, page indexing, and face scans when faces are on;
  - frames per minute on the ordinary set, gap frames included;
  - JPEG bytes per frame, and seconds per frame for the decode, the picture encode, OCR and the text embedding.
- **Search cases.** An evaluator lane keys questions from slide text, from speech and from both, with a non-video control set. Each case-by-case difference is reported with its interval.
- **Baseline.** Task group 1 runs every measure on the current code. It also records each "both" question that misses where its slide form and its speech form hit.
- **Check for a candidate density.** One run on the held-out part decides. Every frame count, hold and latency in it includes the gap frames. All of these must hold:
  - recall at the candidate exceeds recall at 2 frames per minute, with the interval's lower bound above zero;
  - precision does not fall by more than 0.05;
  - no hold writes or removes more than 40 frames, and the median longest hold at the candidate is at most twice the median 40-frame commit hold, over 5 interleaved runs. Holds of equal work vary widely between runs on one instrument, so the bound allows for noise and still catches a hold that grows with the frame count;
  - peak worker memory stays at or below the baseline's at 40 frames;
  - no search case, the control set included, regresses without a matching gain;
  - `governed-hybrid` passes at the candidate under Scale's latency proof.
- The release default of 2 needs no recall check: at or below 20 minutes it keeps today's budget, and above that it only adds frames. It still takes Scale's latency proof and D5's hold bound.
- The ordinary set's frames per minute and the CPU per video hour are reported, not gated. The budget formula and the hard ceiling bound them, and the user note states the cost.

**D8. A keyframe shows the time it names.**
- Every sampler reads a keyframe through one helper, `embeddings._keyframe_at`. It returns the keyframe at or before a time.
- **Trimmed clips.** A clip trimmed without re-encoding keeps its first keyframe before the cut, and no player shows it. A read there returns the first shown frame, under that frame's own time.
- **Seek.** The helper rounds the time to a whole timestamp. Truncation fails: a keyframe's own time divided by the time base can fall just under its whole timestamp, and the seek then lands on the keyframe before. Scene mode always asks for a keyframe's own time, so a scene could store the picture of the scene before it.
- **Slack.** The helper allows 1 ms, because a stored frame names its time in whole milliseconds. D5 rebuilds lost vectors and completes a partial set from those stored times, so the read by a stored time must return the same picture.
- **Landing on a neighbour.** A seek can land beside the wanted keyframe: after it in a transport stream, which has no index, or before it in a trimmed clip with reordered frames.
  - Scene detection and the face scan ask for a keyframe's own time, so they check the time they got. On a miss they walk the packets from the landing, or from 1 s and 10 s earlier, to the last keyframe at or before the time, and decode onward from its packet.
  - It walks packets, not frames, because a decoder that skips the other frames can return keyframes out of order.
  - The uniform sampler and the `read_media` video read ask for times between keyframes. They take an early landing, at one seek and one decode per time, because a walk would read the rest of a long keyframe interval for each of them. Only a late landing starts them earlier.
  - So a `read_media` time just after a keyframe of a trimmed clip with reordered frames can still show the interval before it. `serve-media-moments` replaces that read.
  - If no frame shows at or before the time, the read skips it, as a failed decode does today.
- **Clock.** Every sampler counts from the start of the file, as a player does. The transcript counts from the first sound, which is the same moment unless the picture starts before the sound. Until now they used raw container time, so a recording whose timestamps start late had times outside its own length, and D1's window would have failed there. The start of the video stream is the wrong origin: a clip cut without re-encoding can carry sound for seconds before its first picture, and its pictures would then run ahead of its speech.
- **Uniform sampler.** Each frame names its own decoded time, not the sample time. Samples that land on one keyframe yield one frame, because the picture index holds one row per video and time.
- **Default installs change.** With scene frames off, a video processed after this change gets the times of its decoded frames. The picture vectors and find results therefore differ from the earlier ones only where the earlier times or pictures were wrong. The delta modifies the requirement that promised byte-identical rows.
- **Stored data.** Nothing is re-processed by this change. Until D5 ships, processing a video again replaces its frames and vectors and so repairs them. After D5, only re-detection can, and D6 says how it finds and replaces such a frame.
- **Faces.** An owner's "not this person" mark names a face by its frame time, within 1 ms. When a video indexed by the uniform sampler is processed again, its frame times move, and such a mark on that video no longer matches. Face search is off unless an owner turns it on, and its release to users has not happened, so no mark is migrated.

### Finding a moment by what was on screen

**D9. One change, one batch.**
- This change takes the work for finding a moment by its picture. A second change would split one outcome across two reviews of the same search and detection code.
- Rejected: a separate change for ranking and coverage. It would repeat this change's context and wait on its budget and re-detection.
- The re-detection operation (D6) is how a stored video gets D12 and D13. The proof re-detects the test video for that reason.

**D10. A hit shows the frame of the match that found it.** This restores the existing requirement "Find Groups Frames Under the Parent Video": a picture-lane video hit resolves its frame by the match's time.
- **Precedence.** The hit's `scene_frame` is the first of these that exists:
  1. the frame page of the video that BM25 ranks highest among those that hold every query word (the whole-word test);
  2. the same for the keyword lane;
  3. the stored frame nearest the picture match's time (`clip_frame_ts`), when the picture lane matched the video;
  4. the frame page that the vector lane folded in;
  5. the stored frame nearest a speech time that a passage match or a matched vector chunk gives;
  6. the frame page that a lexical lane folded in without every query word. So a video found only by such a frame shows it, also when its transcript holds the first query word.
- **The whole-word test.** A frame page holds every query word when `find_policy.stem_word_coverage` finds each word of `find_policy.query_word_stem_groups(query_norm)` in the page's stems: present equals total. Both compare whole stemmed tokens, so "on" does not match inside "money".
  - The stems are the page's `stem_set`: its title, search body and metadata terms. In a search restricted to pictures they come from the page's `fts.stemmed` column instead. D11 writes that column from the body that `find_types.split_tag_paragraph` leaves, so the tag paragraph does not count.
  - The test reads that column for the lexical frame candidates of a result page's video hits in one query, as `lexstore` already reads `fts.stemmed` by path.
  - Not `find_results.stem_tokens_present`: it stems each whitespace word whole, so a word with punctuation never matches. A web address shown on screen then lost its frame in the replay. The coverage test splits such a word and needs each part.
- **Which speech time counts.** Rule 5 takes the time of `_transcript_match`, the part match's `passage_ts`, or the first timed line of the matched vector chunk. The last fallback of `transcript_ts_for_hit` takes the line before the first query word's first substring in the body. That time chooses no frame; it still fills `transcript_match_at`, as today. The build makes `transcript_ts_for_hit` report which source gave its time.
- `scene_match_at` names the shown frame's time. A frame page that lent text keeps its evidence role whichever frame the hit shows.
- **Why a lexical frame needs every query word.** A lexical lane can fold in a frame whose words match only part of the query. That frame then shows a picture that nothing matched, while the picture lane matched the video elsewhere. Under the rule "a BM25 frame wins", such a frame takes the hit. The whole-word rule keeps the picture match.
- **Why the vector lane comes after the picture.** The vector lane embeds the frame's words, not its picture. In the replay of the logged search it folded in a frame whose OCR text was near the query, and the hit showed that frame instead of the picture match.
- **A query for words on screen keeps its frame.** The frame that shows the words holds every query word, so rule 1 shows it. The text probe in the proof checks it.
- **Frame lookup.** The nearest stored frame comes from the lexical catalogue, not from a folder listing. One query per result page reads the frame pages of every video hit on the page (`pages` by `emitted_parent_path`, with `frame_ts` from `ranking_json`). Today `scene_frames.nearest_frame` lists the frames folder once per video hit, at two call sites in `find.py`.
  - When the catalogue has no complete answer, the lexical lanes already fall back to their reference scan, and D10 falls back to `nearest_frame`. That path is the degraded one, and it keeps today's cost.
  - Where two frames share a time, the frame with the higher index wins, as `nearest_frame` decides today.
- Rejected: the frame of the lane with the largest fused contribution. Rank-only fusion makes that contribution a rank artefact, and the hit would change frames when an unrelated page enters a lane.

**D11. Retired tag text gives no vote in a picture search.**
- **Rule.** OCR text on any frame, old or new, keeps its lexical and vector vote in every search. Only the retired tagger's tag paragraph loses its vote, and only in a search restricted to pictures while the picture lane runs. The picture rows keep their vote.
- **Why.** The tag paragraph is the picture model's own zero-shot output, stored as words. In a picture search the picture lane already holds that evidence, so the tag paragraph counts it twice.
- **Index-time split.** When the index builds a frame page's rows, `find_types.split_tag_paragraph`, beside `searched_media_body`, splits off the tag paragraph. D10's word test reads the text it leaves. It is the last paragraph of the extracted text, on a page whose extraction names the tagger's `+tags` component, when it starts with the tagger's `Tags:` prefix. Both values are closed parts of a retired writer's format, and they live in one constant with that reason.
- **Rows.** The paragraph keeps its text and goes into its own field:
  - the lexical `fts` table gains a second column, `generated`;
  - the `tri` table gains a third column, `generated_lower`;
  - each text-vector chunk records its kind, `text` or `generated`. The tag paragraph is already a chunk of its own.
- **Searches.** A search without the picture restriction reads every column and every chunk:
  - FTS5's `bm25()` takes a row's length over all its columns, so the scores equal today's;
  - the keyword lane verifies its tokens against every column.
- A search restricted to pictures filters `fts` to the title and `stemmed` columns, skips `generated_lower` in the keyword verification, and adds one mask on the chunk kind in the vector scan. No search reads front matter for this rule.
- **Rebuild.** The lexical schema version rises, and the catalogue rebuilds from the pages through its existing migration path. The text-vector index re-chunks the frame pages that the tagger touched through its normal re-index; no other page is re-embedded.
- **Proof on a video that was not re-detected.** The replay of the stored vectors split the tag paragraphs of every tagged frame. On such a video, a query for a frame's OCR words kept its rank. A query for its tag words lost its keyword vote and fell.
- **Paths.** The exact-v4 profiles disable the picture lane, so the restricted rule never applies there, and their catalogue keeps one column. Standalone pictures keep today's ranking; their tag text is a follow-up.
- Rejected: a rule that reads `extracted_by` from each frame candidate's front matter at search time. It would read front matter per search, and it would take the vote of an older frame's genuine OCR text too.
- Rejected: a score-aware fusion of the picture lane on picture searches (Bruch, Gai and Ingber, 2023). Tag words match the lexical lanes as fully as OCR does, so their normalised scores stay high and the double count remains. The weights also need a keyed set to tune, and they would move every picture search.
- Rejected: stripping the tag paragraph from stored text. That rewrites Evidence pages, which the retirement change deferred until evidence binds the generated span. D11 rewrites only derived index rows.

**D12. A change inside part of the picture starts a scene.**
- Detection keeps its anchor model and its whole-frame rule. It adds a tile rule on the same 64×64 grayscale picture, so it decodes nothing more.
- **Tiles.** The picture splits into a grid of `video_scene_tile_grid` tiles on each side, default 4. A tile's step is the mean absolute difference between the same tile in two consecutive candidates, from 0 to 1.
- **Cut.** A tile cuts a boundary when its step exceeds the tile threshold T, and each of its N preceding steps stayed below T/2. A tile with fewer than N preceding steps cannot cut.
  - The rule reads only consecutive candidates, so it does not depend on the scene's anchor.
  - A content box holds still between its own changes, so each abrupt change cuts.
  - A camera inset or a chat panel in steady motion changes by a similar amount at each step. Its steps then stay below T, or the steps before a large one already exceed T/2, so it never cuts.
- **Score.** A tile boundary scores step / T times the whole-frame cut line, min(hash threshold / 64, histogram threshold / 2). A tile change at its threshold then scores as a whole-frame change at its own. A boundary's score is the larger of that and its whole-frame score, and the budget merge reads it.
- **Defaults.** T (`video_scene_tile_threshold`) is 0.08, N (`video_scene_tile_still_steps`) is 3 and the grid (`video_scene_tile_grid`) is 4. An install sets each in configuration (D3).
- **How they were set.** A replay of candidate metrics on a recording with a small content box beside a moving camera inset chose them; its results stay in the programme's private record. A grid of 1 reproduces today's frames exactly.
- **Why a grid.** With four tiles on each side, a square box of one eighth of the picture covers at least half of one tile wherever it sits. A change inside such a box reaches at least half of that tile's pixels, but only an eighth of the whole picture's.
- **Settings.** The grid takes 1 to 8 tiles a side; 1 turns the tile rule off and keeps today's detection. T takes 0.01 to 1, and N takes 1 to 8. A value outside its range reads as its default.
- Rejected: a still test since the anchor. It made a cut depend on how far the anchor lay behind, so one moving step long ago could block a later abrupt change.
- Rejected: lower whole-frame thresholds. A small box stays a small share of the hash and the histogram, and a lower threshold cuts on camera motion.
- Rejected: PySceneDetect. It needs OpenCV, decodes every frame and scores the whole frame, and this change takes no new decoding dependency. D12 takes its rolling-motion idea per tile.
- Rejected: a picture-model distance between consecutive keyframes. It would run the picture encoder on every candidate, not once per scene.

**D13. No long stretch without a frame.**
- After the budget merge, detection walks the kept frame times with the video's start and end. Where a stretch exceeds the gap, it adds scenes at the candidates nearest to evenly spaced times, so no stretch exceeds the gap.
- The added scenes are ordinary scenes: each gets a vector, a frame and the `frame_clock: file` marker. D5's batches and D6's re-detection treat them as any scene.
- They come from the metrics pass's keyframe candidates, so the exact read (D8) holds. A stretch with no candidate inside it, such as one keyframe interval longer than the gap, stays as it is.
- **Count.** A video gets at most 60 gap frames. The gap in force is the larger of `video_scene_max_gap_secs` and the video's length divided by 60, so a video longer than an hour spreads its 60 frames evenly.
  - Gap frames do not spend the scene budget. They count against the hard ceiling (D4), after the detected scenes, and in D7's frame counts.
  - On an exact-v4 vault they fill only the room that the catalog's capacity leaves.
  - Each gap frame costs what any frame costs (D4).
- **Setting.** The default is 60 seconds. Valid values are 0, which turns the rule off, and 15 to 3,600; any other value reads as the default. A deeper pass (D15) uses its own gap.
- **Why 60 seconds.** A moment on screen for a minute or more then always has a frame inside it, up to an hour of video.
- A talking-head video still detects one scene; its frames then come from the gap alone. The uniform fallback keeps its own spacing.
- Rejected: a merge that refuses to open a long stretch. Under a small budget it keeps weak boundaries, and it still leaves a static stretch without a frame.

**D14. Two restorative fixes.**
- **Offload waits for a store that does not answer.** Today `_offload_disposition` waits only on `MEDIA_STORE_BUSY` and transient operation codes. A store deadline (`StoreReadTimedOut` and the other deadline expiries) fails the job, so a slow store fails a video's frames.
  - The fix waits on a store deadline too. The job returns to the queue with its attempt count unchanged.
  - `status` reports the job as waiting for the media store, with the error's first line.
  - `media_store` marks the deadline class in one place, and the rule reads that mark. A configuration fault, such as no store configured, still fails the job.
  - No canonical requirement states this wait for offload. The new requirement in `personal-original-eviction` states it. Its precedent is the attempt-unchanged wait for hydration capacity in the active change `add-cloud-media-store`.
- Rejected: waiting on every `MEDIA_STORE_UNAVAILABLE`, as hydration does. That code also carries permanent faults, and an offload would then wait for good on a store that cannot work.
- **The startup scan reads the whole front matter.** It reads `parent_media` through `scene_frames.frame_page_parent`, not from the first 800 characters. It drops the picture rows that an earlier scan gave scene frames. This restores the existing scene-frame contract and needs no new requirement. It reuses the fix built on the earlier branch of this change.

**D15. An agent can ask for a deeper pass.**
- **Operation.** `redetect-scenes` takes three optional fields: `start_sec`, `end_sec` and `max_gap_secs`. A request that sets any of them is a deeper pass over one video, and it needs both `start_sec` and `end_sec`. The range has no default, so no pass covers a whole video unless the agent names that range. With no field set, re-detection runs as D6 says.
- **What it does.** Inside the range, the pass reads every keyframe, with no thinning. It keeps every boundary that D12 and the minimum scene length allow, and merges none for a budget. It then adds gap frames so that no stretch in the range exceeds `max_gap_secs`.
- **It adds; re-detection removes.** The pass commits frames at times that no stored frame holds, through D5's batches, and trashes nothing. It keeps the video's stored picture rows and encodes only the new frames.
  - Its frames carry no mark of the pass. A later re-detection of the whole video keeps one only where detection at the settings in force finds its time or a page links to it, and trashes the rest (D6). So re-detection is the owner's undo for a pass, and the frames that the system adds stay bounded by the install's settings.
- **Bounds.**
  - A request without both `start_sec` and `end_sec` is refused, and the refusal says to name the range. An `end_sec` past the end reads as the end.
  - `max_gap_secs` defaults to 10 and takes 4 to 600, from the minimum scene length up.
  - The video's frames after the pass stay within the hard ceiling (D4). When the ceiling binds, the pass keeps the strongest boundaries first, then the gap frames, and the reply says how many it left out.
  - A deeper pass names one video; with `paths`, the operation refuses and says to name one video in `path`.
- **Reply before the work runs.** The operation queues one job and replies at once with the job's id. Its first sentence names the video, the range and when the job is expected to run. The reply then states:
  - what is already indexed: the frames stored in the range and in the whole video, and the longest stretch in the range without a frame;
  - the most frames the pass can add: the range divided by the minimum scene length plus the range divided by the gap, within the ceiling's room;
  - the bytes: that count times the mean JPEG size of the video's stored frames, plus 2 KiB of picture row per frame, plus 4 KiB of text row per OCR paragraph;
  - the work: one exact decode, one picture encode and one OCR run per frame, and a text embedding only for a frame with text;
  - the time before the work runs: the jobs ahead of it times the median time of the install's recent jobs of this kind, or `unknown` when the install has none.
- `status` reports the pass's result: frames added, frames left out by the ceiling, and the time it took.
- **The agent follows the job.** The pass is an ordinary media job, so the agent does not wait on it.
  - While it runs, `status` for the video reports its progress: the step, the frames encoded and the frames committed so far against the reply's bound, and the time so far. The worker writes both counts to the video's request row after each batch.
  - **Frames land as it runs.** Today `embed_video_scenes` encodes every decode batch before it returns, and the frames commit only after all the vectors are stored. A deeper pass instead works in D5's batches of 40 frames. For each batch it encodes the frames, stores their picture rows and commits the frames, before it decodes the next batch.
  - The batch's picture rows replace rows only at the batch's times. Today `ClipIndex.upsert_frames` first deletes every row of the video.
  - This order is safe because the pass only adds frames. A stop between a batch's rows and its frames leaves picture times without a frame, and the rerun of the pass or completion (`scene_work._complete`) adds a frame at each.
  - An agent reads the committed frames with `list_directory` or `get` on the video's frames folder. `read_media` decodes the video, so it is not the way to check a running pass.
  - **A store-mode media child is a known limit.** It cannot commit to the vault's store, and it hands its frames to the parent in the job's one result. There the pass keeps today's order: its frames land when the job ends, and `status` shows 0 frames committed until then.
    - The reply and `status` say so: in this case the reply says the frames appear when the job ends, and `status` reports frames encoded while it runs.
    - The owner's server may run in store mode with a media child. Handing off one result per batch needs `media_job_results` keyed by job and batch (today by `job_id` alone, media_jobs.py:1243); that is a follow-up change, not this one.
- **Asking again.** The user can ask for more of the same video later.
  - A later pass over the same or an overlapping range adds frames only at times that no stored frame holds. It decodes the range again, but it encodes, OCRs and indexes only the new frames.
  - When the stored frames already meet the request's range and gap, the operation queues nothing. Its reply says so and states the frames already indexed.
  - **One request per video at a time.** While a request for the video reads `queued`, which D6 derives and which covers a running job, a new request of either kind, plain or deeper, records nothing and queues nothing. Its reply gives that job's id, its kind and, for a pass, its range. The agent asks again when that job ends.
    - This replaces D6's rule that a request made while the job runs stays queued and runs after it. One request row cannot hold a running pass's range and a later request's range.
    - `scene_redetection` keeps one row per video, keyed by `binary_rel`, with no column for a range or a gap. The change adds `start_ms`, `end_ms` and `max_gap_ms`, null for a plain request, and the `encoded` and `committed` counts. An existing table gets them through `ALTER TABLE ... ADD COLUMN`, as other columns of the job store do.
    - The job reads the range and gap with the request counter when it starts. The counter and the merge stay for a request that finds none `queued`.
- **Surface.** The three fields add about 500 bytes of schema to `process_media`. The tool-surface digest moves through the repository's two-phase rollout.
- **Refusals.** The pass refuses as D6 does: an exact-v4 vault, scene frames or picture search off, or an unreadable governance store. It also refuses a range whose start is not before its end.
- Rejected: a new tool. One more field set on the existing operation keeps one obvious operation for "look at this video more closely".
- Rejected: a per-request ceiling. The hard ceiling stays the install's configuration, so one request cannot grow a video without bound. The reply names the ceiling when it binds.
- Rejected: an exact frame count in the reply before the run. It needs the metrics pass, which is the work the job does. The reply states a bound, and `status` the actual count.

**Where the code does it.** Each mechanism that D15, the pass's job behaviour and the text-embedding skip (D4) rely on. "Today" cites the code on this change's branch before the build; "The change" is what the build makes it do. Paths are under `src/evermatter/`.

| Mechanism | Today | The change |
|---|---|---|
| `redetect-scenes` refuses a request without a path, then checks the vault-wide refusals | `commands.py:12043-12046` | adds the three fields; refuses a pass without both ends or with `paths` |
| The operation records the request, then enqueues the video's one job row | `media_processing.py:1804-1806`; `media_jobs.py:1149` (`job_key` is unique) | reads the request's state first; on `queued` it records and enqueues nothing and replies with that job's id |
| One request row per video, keyed by `binary_rel`, without a range or a gap | `media_jobs.py:1234-1240` | adds `start_ms`, `end_ms`, `max_gap_ms`, `encoded` and `committed` |
| An existing table gains a column | `media_jobs.py:1483-1486` (`_migrate_match_stage`) | the same step adds the five columns |
| Each request counts up `request_seq`; a job ends only the request whose count it read | `media_jobs.py:3118-3133`; `media_jobs.py:3136-3150` | the request also writes its range and gap and zeroes the counts |
| The job reads the request and its count before its scene work | `media_worker.py:2513-2524`; `media_jobs.py:3218-3240` | also reads the range and gap |
| `status` and the reply derive `queued` from the video's job row | `media_jobs.py:518-523`; `media_jobs.py:3273-3300` | none; the operation reads it before it records |
| Frames decode in batches of 8, and every batch is encoded before the function returns | `embeddings.py:1055`; `embeddings.py:1187-1197` | the pass stores rows and commits frames for each 40 frames before it decodes more |
| A video's picture rows are replaced as a whole | `clip_index.py:251-264` | adds a write that replaces rows only at one batch's times |
| The worker stores the picture rows, then persists the frames | `media_worker.py:2659`; `media_worker.py:2681` | the same order, per batch |
| Frames commit in holds of at most 40, and only at times without a frame | `scene_frames.py:150`; `scene_work.py:243-280`; `scene_frames.py:362-385` | none |
| Completion adds a frame at each picture time without one | `scene_frames.py:357-359`; `scene_work.py:97-98`; `scene_work.py:203-219` | none |
| A store-mode media child hands its frames to the parent in one result per job | `media_worker.py:1004-1008`; `media_worker.py:2938`; `media_jobs.py:1243-1244` | none; the known limit |
| `status` reports one video's scene state | `media_jobs.py:4430-4472` | adds the frames encoded and committed, and the range |
| The placeholder that an extraction without text writes | `extract.py:113`; `extract.py:158-161` | none |
| The retired tagger wrote only the tag line when OCR found no text | `src/exomem/extract.py:1525` and `:1663` at the parent of commit 10a3ec19eb | none |
| A frame page names its video in `parent_media` | `preserve.py:2259-2268` | the skip reads it |
| The text under `## Extracted text` | `preserve.py:1954-1961` | the skip compares it, stripped, with the placeholder |
| Every index writer and rebuild chunks a page through one seam | `embeddings.py:1379` | returns no chunk for a frame page whose text is the placeholder |
| A page without chunks and without a stored row is current | `deferred_index.py:2997`; `deferred_index.py:3072-3080` | none |

**Withdrawn decisions.**
- **Slide text joined into the video's segment chunks.** Reasons:
  - The joined text depends on each frame page's membership, which the code evaluates at read time (`membership.py`). A policy edit re-indexes nothing, so the stored text fails open.
  - Segment chunks exist only with `EVERMATTER_SEMANTIC_SEGMENTS` (`embeddings._chunks_for_page`), and they feed the vector lane only. The lexical lanes read page text. The exact-v4 catalog measures projection text (`catalog_publication._target_vector_measurements`).
  - Search already maps frame matches and speech matches onto one video hit. The loss on a split query is unmeasured.
  - The baseline measures it. A join gets its own change only if "both" questions miss.
- **Spoken lines on a frame page read.** D2 serves the lines from the video's own page under that page's release. A frame read needs the video's release decided for a reader of another item.

**Scale.**
- Each frame is one page in full text, embeddings, the lexical catalogue and admission, and one picture row. A video adds at most the hard ceiling of each, plus the linked frames that re-detection keeps.
- **Frame pages count against the page target like any page.** Nothing caps them across the vault. At the release density, a video hour of slides adds up to 120 detected pages and 60 gap pages, so 100 hours can add 18,000. A deeper pass adds more within the ceiling. The user note states the cost, and the install's ceiling bounds it.
- **Latency proof.** The build runs these before and after, on a generated vault at the load target where half the pages are frame pages, at the release density and at each candidate density, gap frames included:
  - `governed-hybrid`, which gates;
  - `governed-stage-clip`, with the videos' picture rows, reported as a diagnostic;
  - `governed-stage-hydration`, on a result page of video hits, reported as a diagnostic.
- **D10's frame lookup.** One catalogue query per result page replaces a folder listing per video hit, so hydration no longer grows with the frames per video. The listing stays only on the degraded path where the catalogue has no complete answer.
- **D11's cost.** One column filter on `fts`, one skipped column in the keyword verification, and one boolean mask in the vector scan. No search reads front matter for it. The rebuild re-chunks only the frame pages that the retired tagger touched.
- **Candidate pools.** The lexical lanes fetch three times the candidate depth before `collapse_frame_children` runs. Many frames of one video can take those places. The control set measures the effect.
- **Face scans** grow with the frame count when faces are on. The hard ceiling bounds them, and task 5.4 adds the cost to `add-face-search`'s estimate.
- **The picture lane's restricted scan.** In a search restricted to pictures, `ClipIndex._brute_force` builds its row filter with a Python loop over every picture row. That cost grows with every frame this change adds. The build replaces the loop with one vectorised membership mask (task 6.7), and the latency proof covers it.
- **D12 cost per candidate.** Sixteen tile means on a 64×64 picture and a window of N steps per tile, beside the hash and histogram that detection computes today.
- **D15's cost** is the cost of the frames it adds (D4), and the reply states it before the job runs. Inside its range it reads every keyframe, which the metrics pass already decodes; only the thinning is skipped.

## Risks / Trade-offs

- **The check may not raise the default.** Then the release density stays at 2 frames per minute. An install or a deeper pass still reaches more frames.
- **Frame pages crowd the page target.** Nothing enforces a share. Mitigation: the hard ceiling bounds one video, the user note states pages per video hour, and the latency proof covers a vault whose pages are half frames.
- **A threshold set low fragments ordinary video.** Mitigation: the minimum scene length, the budget and the hard ceiling bound the frames per video.
- **A partial frame set.** A failed batch or a stopped replacement leaves one until a re-run, `backfill-media` in file mode, or `redetect-scenes` in store mode completes it. A store-mode vault does not complete one on its own. Search still works on the frames that committed.
- **Re-detection trashes frame pages, and recovery cannot restore them into Evidence.** Mitigation: a linked frame stays, a trashed page stays readable, re-detection at the earlier settings regenerates the frames, and an unchanged video is left alone.
- **A re-detection undoes a deeper pass.** It trashes the pass's unlinked frames that the install's settings do not keep. Mitigation: a page that links to such a frame keeps it, and the agent can ask for the pass again.
- **The spoken lines are a new release of page text.** Mitigation: one gate (`release_level_for`), full release only, the page read's receipt, and a review of D2 as a release surface.
- **A window centered on speech can miss a matched frame.** Mitigation: the hit's `scene_frame` still names that frame, the agent can read it or widen the window, and a picture search centers on the picture match.
- **Genuine OCR that begins with the tagger's prefix in a tagged frame's last paragraph loses its vote in a picture search (D11).** Mitigation: the rule needs both the `+tags` engine and the prefix, it applies only in a picture search, and the text stays indexed for every other search.
- **More frames can move the picture model's best row out of the moment.** A denser set gives the model more rows to rank. Its best row for a description can then fall at a time outside the moment that the person meant. Mitigation: task 7.1 keys each moment from the raw frames, the server proof records pass or miss, and the next action's window lets the agent read around the match.
- **A frame whose OCR misreads one query word loses rule 1 (D10).** The picture match or the frame's own lexical vote then decides. Mitigation: rule 6 still shows a lexical frame when nothing else matched the video.
- **The picture model misses some descriptions.** More frames give the model more chances, and D10 shows the right frame when it matches. They do not fix a description that the model does not match to any frame. The proof records such a miss as the model's, not as coverage.
- **The tile rule cuts on a busy layout (D12).** Mitigation: tiles in steady motion never cut, the minimum scene length, the budget and the ceiling bound the cuts, and a grid of 1 restores today's detection.

## Migration Plan

Every decision ships in one release. Scene mode stays off by default. With it on, videos processed after the release get the length-sized budget, the tile rule and gap frames; a stored video gets them only through re-detection (D6) or a deeper pass (D15). D11's index rows rebuild through the normal index path, and no page changes. Commits in batches change no stored data. Rollback: set the ceiling to 40, the tile grid to 1 and the gap to 0, and re-detect each video that gained frames while this release runs; the previous release has no re-detection. Re-detection trashes every unlinked frame that those settings do not keep, deeper-pass frames included, and names each linked frame that stays. Then revert the release, which reverts the next action's window, D10, D11 and D14. Rolling back D11 needs the previous release to rebuild a catalogue at a newer schema version, and task 6.5 checks that before the release.

## Open Questions

- **For the owner: tuning per client.** This design gives one detection setting per install. Is tuning per client wanted beyond that? "Client" can mean a customer, a vault, a source or a collection. Until the owner answers, the design keeps one value per install.
- Tag text on standalone pictures in a picture search waits for its own change. It needs the same rule as D11, without re-detection as the cleanup.
- These wait for their own changes: default-on, a picture model that matches more descriptions, the linear frame commit, re-detection on exact-v4, scene frames in a Cloud cell (after Cloud image-search acceptance, under the scene-frame non-goal of `add-cloud-multimodal-processing`), and an index join if the baseline shows a miss.
