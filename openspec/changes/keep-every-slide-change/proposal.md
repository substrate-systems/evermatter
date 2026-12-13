## Why

Many kept videos are presentations: a talk, a course, a call with shared slides. The person wants to find a moment by what was on screen or by what was said, then see it and read it.

`video-scene-frames` (behind `EVERMATTER_VIDEO_SCENE_FRAMES`) already keeps one OCR'd frame per detected scene. It searches frame text and pictures, and returns one hit per video with the matched frame and time. Four gaps remain:

- **A long presentation loses slides.** Scene mode keeps 40 frames per video by default and merges the weakest changes above that. All frames commit in one hold of the vault boundary, which grows faster than the frame count.
- **A stored video keeps its old frames.** No action re-detects it after a setting changes.
- **An agent cannot open a moment in one call.** A video hit's next action samples the whole video, and no read returns the words spoken at a time.
- **Tuning is partly fixed.** Two thresholds are environment-only and one is a constant.

## What Changes

**Ships first, because it needs no measurement:**

- **A video hit opens at its moment.** The next action's `read_media` call holds a window around the time that the match names: the speech, else the picture, else the frame.
- **A windowed video read returns what was said.** It adds the transcript lines spoken in the window when the reader's release of the video's page is full. It names the transcript's state when no line can be returned. It writes nothing to the vault.
- **Detection thresholds are configuration.** The change threshold, the histogram threshold and the minimum scene length are read from the environment, then the install's configuration file, then defaults.
- **A keyframe shows the time it names.** A seek could land one keyframe early or late, so a stored scene frame could show a neighbouring scene. The uniform sampler named the time it asked for, not the time of the frame it got. This part also changes a default install, where scene frames are off.
- **A baseline.** Private proving sets measure the current path before detection changes.

**Ships when the gate sets a frame limit:**

- **The scene budget follows the video's length.** The budget is the larger of today's cap and the video's minutes times a frames-per-minute setting, up to a ceiling. The ceiling defaults to today's cap. An install raises it up to a built-in limit that the gate sets.
- **Frames commit in batches of at most 40.** Each batch takes its own hold, so no frame commit holds the vault longer than today's. A commit adds missing frames and never clears frames of the video's current bytes. A changed video's old frames clear in holds of at most 40, and re-detection finishes a stopped replacement. Older frames that carry no video hash always count as current; after a replacement they stay until the owner re-detects the video. A video counts as done only when each of its picture vectors has a frame, and completion adds frames at the stored vector times without detecting again. A re-run, `backfill-media` in file mode or re-detection in store mode completes a partial set.
- **Re-detection is an owner action.** The media command gains a `redetect-scenes` operation for named videos. It keeps each stored frame whose time detection keeps and adds the missing ones. Then it moves the rest to the vault trash, except frames that another page links to. A trashed frame page stays readable, but recovery cannot restore it into Evidence.

**What each serving path gets:**

- A file-mode vault and a store-mode vault get every part.
- An exact-v4 vault gets the windowed next action, the spoken lines and the settings. Its budget stays at 40, its frames commit in one batch, and it refuses re-detection. The design gives the reasons.
- A Cloud cell makes no scene frames. It gets the windowed next action where it serves video reads, and its video read still returns frames only.

**Withdrawn from the earlier revisions:**

- **Slide text joined into the video's segment chunks.** It stored a release decision in chunk text, and it reached one search lane on one serving path. Search already returns one hit per video for frame matches and speech matches. The baseline measures whether a join is needed.
- **Spoken lines on a frame page read.** The windowed video read serves the lines under the video's own release.
- **Waiting for a linear frame commit.** Bounded batches bound the hold now, outside exact-v4.

The feature stays default-off. Each new path soft-fails:

- a bad setting reads as its default;
- a re-detection removes no stored frame until every added frame has committed;
- a read without releasable lines returns frames only.

No new model runs. Detection compares hashes and histograms. OCR and picture vectors are the existing frozen transducers, and the spoken lines are stored transcript text.

Out of scope:
- Scene frames on by default, a higher default ceiling, and scene frames in a Cloud cell.
- Generated frame descriptions. The pure-substrate rule governs them.
- Picture-search vectors per frame page, and face recognition on frames.
- Re-detection and a budget above 40 on an exact-v4 vault.

**Open question for the owner.** Detection tuning here is one value per install. Is tuning per client wanted beyond that? "Client" can mean a customer, a vault, a source or a collection. Until the owner answers, the design works with one value per install.

## Capabilities

### Modified Capabilities

- `video-frames`: a video hit's next action opens at its matched time, and a windowed video read returns the spoken lines.
- `video-scene-frames`: settings read from configuration, a scene budget that follows video length, frame commits and changed-video clears in bounded batches, completion without a second detection, and owner re-detection.

## Impact

- **Code:**
  - `read_next_action.py`: the window and the `say` text;
  - the `read_media` video read in `commands.py`: the spoken lines and their states;
  - `mode.py`: a float setting reader;
  - `embeddings.py`: settings reads, the budget and bounded decode batches;
  - `scene_frames.py` and the media worker: bounded commit batches, the time comparison and the trash step;
  - `backfill.py`: the completeness check and the add rule;
  - the media command and the media worker: the `redetect-scenes` operation and its job.
- **Tool surface:** no new tool. The media command gains one operation, and a windowed video read gains spoken lines. The schema fixtures, the tool-surface contract, the hosted renders and the skill scaffold follow.
- **Storage and compute:** up to the limit in frames, OCR runs and page-index rows per long video. Frame pages count against the page target, and nothing caps them across the vault.
- **Undo:** set the ceiling back to the keyframe cap and re-detect. Stored videos keep their frames until then.
