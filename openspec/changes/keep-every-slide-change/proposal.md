## Why

Many kept videos are presentations: a talk, a course, a call with shared slides. The person wants to find a moment by what was on screen or by what was said, then see it and read it.

`video-scene-frames` (behind `EVERMATTER_VIDEO_SCENE_FRAMES`) already keeps one OCR'd frame per detected scene. It searches frame text and pictures, and returns one hit per video with the matched frame and time. These gaps remain:

- **A long or busy video loses moments.** Scene mode keeps 40 frames per video by default and merges the weakest changes above that. The owner judged 40 frames per video too few. All frames commit in one hold of the vault boundary, which grows faster than the frame count.
- **A stored video keeps its old frames.** No action re-detects it after a setting changes, and no action looks at one part of it more closely.
- **An agent cannot open a moment in one call.** A video hit's next action samples the whole video, and no read returns the words spoken at a time.
- **Tuning is partly fixed.** Two thresholds are environment-only and one is a constant.
- **A moment described by its picture is not found.** A person who saved a long stream recording describes what was on screen, and the search fails in three ways:
  - Older frame pages still carry the retired tagger's `Tags:` paragraph. In a search restricted to pictures, that text outvotes the frame that the picture model ranks best.
  - The hit shows the first frame that any lane folded in, not the frame of the match that found the video.
  - Detection reads each keyframe as one hash and one histogram. When the content fills a small box beside a camera inset, its changes barely move them, and a stretch of minutes can keep no frame.
- **Two restorative faults.** Offload of a scene frame fails when the media store does not answer in time. The startup scan misses `parent_media` on a long frame page, so older frames got picture rows of their own.

## What Changes

Every part ships in one release. A measurement run on private proving sets can raise the default frame density after the release; it never holds the release.

**Reading a moment:**

- **A video hit opens at its moment.** The next action's `read_media` call holds a window around the time that the match names: the speech, else the picture, else the frame. In a search restricted to pictures, the picture comes first.
- **A windowed video read returns what was said.** It adds the transcript lines spoken in the window when the reader's release of the video's page is full. It names the transcript's state when no line can be returned. It writes nothing to the vault.
- **Detection thresholds are configuration.** The change threshold, the histogram threshold and the minimum scene length are read from the environment, then the install's configuration file, then defaults.
- **A keyframe shows the time it names.** A seek could land one keyframe early or late, so a stored scene frame could show a neighbouring scene. The uniform sampler named the time it asked for, not the time of the frame it got. This part also changes a default install, where scene frames are off.
- **A baseline.** Private proving sets measure the current path before detection changes.

**Keeping more frames:**

- **The scene budget follows the video's length and how much its picture changes.** Detection keeps every change it finds, up to the video's minutes times a density, 2 frames per minute at release. A hard ceiling per video, 1,000 frames by default, is configuration, and the user note states the cost of each frame. A long, busy video keeps hundreds of frames, and an install that raises the ceiling keeps thousands.
- **An agent can ask for a deeper pass.** `redetect-scenes` takes a range, `start_sec` and `end_sec`, and an optional maximum gap for one video; a pass without both ends is refused. The pass reads every keyframe in the range, keeps every change and fills gaps. It adds frames and trashes none; a later re-detection trashes those that the install's settings do not keep. Its reply states what is already indexed and the frames, bytes, work and wait that the pass costs, before the job runs.
- **Frames commit in batches of at most 40.** Each batch takes its own hold, so no frame commit holds the vault longer than today's. A commit adds missing frames and never clears frames of the video's current bytes. A changed video's old frames clear in holds of at most 40, and re-detection finishes a stopped replacement. Older frames that carry no video hash always count as current; after a replacement they stay until the owner re-detects the video. A video counts as done only when each of its picture vectors has a frame, and completion adds frames at the stored vector times without detecting again. A re-run, `backfill-media` in file mode or re-detection in store mode completes a partial set.
- **Re-detection is an owner action.** The media command gains a `redetect-scenes` operation for named videos. It keeps each stored frame whose time detection keeps and adds the missing ones. Then it moves the rest to the vault trash, deeper-pass frames included, except frames that another page links to. A trashed frame page stays readable, but recovery cannot restore it into Evidence.

**Finding a moment by what was on screen:**

- **A hit shows the frame of the match that found it.** A frame that a lexical lane folded in keeps its place only when its own text holds every query word as a whole stemmed token. Otherwise the picture match's time chooses the frame, before a frame that the text-vector lane folded in. One catalogue query per result page finds the frames, in place of a folder listing per hit.
- **Retired tag text gives no vote in a picture search.** The index stores the retired tagger's tag paragraph in its own field. A search restricted to pictures does not count that field. OCR text on every frame keeps its vote in every search, and other searches are unchanged.
- **A change inside part of the picture starts a scene.** Detection adds a tile grid. A tile that held still for its last few steps and then changes cuts a boundary; a tile in steady motion never does.
- **No long stretch without a frame.** Where detection leaves a stretch longer than a set gap, it adds frames at keyframes inside it. The gap defaults to 60 seconds, and a video gets at most 60 such frames.
- **Restorative fixes.** Offload waits for a store that does not answer, with its attempt count unchanged, and `status` reports the wait. The startup scan reads a frame page's whole front matter and drops the picture rows that frames got by mistake.

**What each serving path gets:**

- A file-mode vault and a store-mode vault get every part.
- An exact-v4 vault gets the windowed next action, the spoken lines, the settings, the tile rule and gap frames within its catalog's capacity, and the restorative fixes. Its budget stays at 40, its frames commit in one batch, and it refuses re-detection and a deeper pass. The design gives the reasons.
- A Cloud cell makes no scene frames. It gets the windowed next action where it serves video reads, and its video read still returns frames only.

**Withdrawn from the earlier revisions:**

- **Slide text joined into the video's segment chunks.** It stored a release decision in chunk text, and it reached one search lane on one serving path. Search already returns one hit per video for frame matches and speech matches. The baseline measures whether a join is needed.
- **Spoken lines on a frame page read.** The windowed video read serves the lines under the video's own release.
- **Waiting for a linear frame commit.** Bounded batches bound the hold now, outside exact-v4.

The feature stays default-off. Each new path soft-fails:

- a bad setting reads as its default;
- a re-detection removes no stored frame until every added frame has committed;
- a read without releasable lines returns frames only;
- a deeper pass adds frames and trashes nothing.

No new model runs. Detection compares hashes, histograms and tiles. OCR and picture vectors are the existing frozen transducers, and the spoken lines are stored transcript text.

Out of scope:
- Scene frames on by default, a new picture model, and scene frames in a Cloud cell.
- Generated frame descriptions. The pure-substrate rule governs them.
- Picture-search vectors per frame page, and face recognition on frames.
- Re-detection, a deeper pass and a budget above 40 on an exact-v4 vault.

**Open question for the owner.** Detection tuning here is one value per install. Is tuning per client wanted beyond that? "Client" can mean a customer, a vault, a source or a collection. Until the owner answers, the design works with one value per install.

## Capabilities

### Modified Capabilities

- `video-frames`: a video hit's next action opens at its matched time, and a windowed video read returns the spoken lines.
- `video-scene-frames`: settings read from configuration, a frame budget that follows video length and change under a configured ceiling, frame commits and changed-video clears in bounded batches, completion without a second detection, owner re-detection, a deeper pass on request, a tile rule for changes inside part of the picture, a bounded maximum gap between frames, and a hit that shows the frame of the match that found it.
- `search-lane-relevance`: in a search restricted to pictures, the retired tagger's tag paragraph gives no vote, and OCR text keeps its vote.
- `personal-original-eviction`: an offload waits for a store that does not answer in time.

## Impact

- **Code:**
  - `read_next_action.py`: the window and the `say` text;
  - the `read_media` video read in `commands.py`: the spoken lines and their states;
  - `mode.py`: a float setting reader;
  - `embeddings.py`: settings reads, the budget and bounded decode batches;
  - `scene_frames.py` and the media worker: bounded commit batches, the time comparison and the trash step;
  - `backfill.py`: the completeness check and the add rule;
  - the media command and the media worker: the `redetect-scenes` operation, its deeper pass and its job;
  - `embeddings.py`: the tile rule and the gap scenes in `detect_scenes` and its metrics pass;
  - `find_candidates.py` and `find.py`: the shown frame and its catalogue lookup;
  - `lexstore.py`, `embedding_index.py` and `find_types.py`: the tag paragraph's own field and the restricted search's filters;
  - `clip_index.py`: a vectorised row filter for a restricted search;
  - `media_worker.py` and `media_store.py`: the offload wait on a store deadline.
- **Tool surface:** no new tool. The media command gains one operation with three optional fields, about 500 bytes of schema, and a windowed video read gains spoken lines. A search restricted to pictures marks its result with `picture_search: true`, 24 bytes. The schema fixtures, the tool-surface contract and its two-phase digest rollout, the hosted renders and the skill scaffold follow.
- **Storage and compute:** each frame costs one JPEG, one picture row, text rows for its OCR, one page, one exact decode, one picture encode and one OCR run. A video holds at most the configured ceiling of frames. Frame pages count against the page target, and nothing caps them across the vault.
- **Undo:** set the ceiling to 40, the tile grid to 1 and the gap to 0, and re-detect each video that gained frames before reverting the release. Re-detection trashes every unlinked frame that those settings do not keep, deeper-pass frames included. A frame that another page links to stays, and the report names it. Stored videos keep their frames until then.
