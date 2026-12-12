## Why

Many kept videos are presentations: a talk, a course, a call with shared slides. The person wants to find a moment by what was on screen or by what was said, then see it and read it.

`video-scene-frames` (behind `EVERMATTER_VIDEO_SCENE_FRAMES`) already keeps one OCR'd frame per detected scene. It searches frame text and pictures, and returns one hit per video with the matched frame and time. Four gaps remain:

- **A long presentation loses slides.** Scene mode keeps 40 frames per video by default and merges the weakest changes above that.
- **A stored video keeps its old frames.** No action re-detects it after a setting changes.
- **An agent cannot open a moment in one call.** A video hit's next action samples the whole video, and no read returns the words spoken at a time.
- **Tuning is partly fixed.** Two thresholds are environment-only and one is a constant.

## What Changes

**Ships first, with no dependency:**

- **A video hit opens at its moment.** The next action's `read_media` call holds a window around the matched time.
- **A windowed video read returns what was said.** It adds the transcript lines spoken in the window when the reader's release of the video's page is full. It writes nothing to the vault.
- **Detection thresholds are configuration.** The change threshold, the histogram threshold and the minimum scene length are read from the environment, then the install's configuration file, then defaults.
- **A baseline.** Private proving sets measure the current path before detection changes.

**Ships after the linear frame commit.** `keep-derivation-out-of-media-holds` names that follow-up, and it has no change yet. Until it merges, the cap stays 40 and stored videos keep their frames.

- **The scene budget follows the video's length.** The budget is the larger of today's cap and the video's minutes times a frames-per-minute setting, up to a ceiling. The ceiling defaults to today's cap. An install raises it up to a built-in limit that the release gate sets.
- **Re-detection is an owner action.** The media command gains a `redetect-scenes` operation for named videos. It leaves a video alone when the detected frames match the stored frames.

**What each serving path gets:**

- A file-mode vault and a store-mode vault get every part.
- An exact-v4 vault gets the windowed next action, the spoken lines and the settings. Its budget stays at 40, and it refuses re-detection. The design gives both reasons.
- A Cloud cell's video read is unchanged: it returns frames only.

**Withdrawn from the earlier revisions:**

- **Slide text joined into the video's segment chunks.** It stored a release decision in chunk text, and it reached one search lane on one serving path. Search already returns one hit per video for frame matches and speech matches. The baseline measures whether a join is needed.
- **Spoken lines on a frame page read.** The windowed video read serves the lines under the video's own release.

The feature stays default-off. Each new path soft-fails:

- a bad setting reads as its default;
- a failed re-detection keeps the stored frames;
- a read without releasable lines returns frames only.

No new model runs. Detection compares hashes and histograms. OCR and picture vectors are the existing frozen transducers, and the spoken lines are stored transcript text.

Out of scope:
- Scene frames on by default, and a higher default ceiling.
- Tuning per tenant, per collection or per kind of video. An install's owner or a Cloud cell's operator sets one value.
- Generated frame descriptions. The pure-substrate rule governs them.
- Picture-search vectors per frame page, and face recognition on frames.
- Re-detection and a budget above 40 on an exact-v4 vault.
- Frame commits in bounded batches.

## Capabilities

### Modified Capabilities

- `video-frames`: a video hit's next action opens at its matched time, and a windowed video read returns the spoken lines.
- `video-scene-frames`: settings read from configuration, a scene budget that follows video length, and owner re-detection.

## Impact

- **Code:**
  - `read_next_action.py`: the window;
  - the `read_media` video read in `commands.py`: the spoken lines;
  - `mode.py`: a float setting reader;
  - `embeddings.py`: settings reads, the budget and bounded frame batches;
  - the media command and the media worker: the `redetect-scenes` operation and its job;
  - `scene_frames.py`: the comparison of detected and stored frame names.
- **Dependency:** the budget and re-detection wait on the linear frame commit.
- **Storage and compute:** up to the ceiling in frames, OCR runs and page-index rows per long video.
- **Tool surface:** no new tool. The media command gains one operation, and a windowed video read gains spoken lines.
- **Undo:** set the ceiling back to the keyframe cap and re-detect. Stored videos keep their frames until then.
