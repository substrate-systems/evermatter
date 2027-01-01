## Why

A person who saves a video or a recording at home wants to find what was on the screen and where somebody spoke about a topic. Both parts are ready, but they are behind settings that nobody finds.

## What Changes

- **Scene pictures.** A personal server keeps one picture for each scene of a newly saved video, with the text on it, up to the limit of 40. Above the limit, the weakest changes of scene merge, so a long presentation can lose slides. The open change `keep-every-slide-change` covers that.
- **Recordings by topic.** A personal server writes the transcript of a new recording with times and cuts it by topic, so that a search leads to the part that speaks about it.
- **Cloud.** A Cloud cell still needs each setting. Its memory is bounded, and a cell that runs out of memory stops for its owner. Task 2.2 measures both parts in a cell and switches them on if the cell keeps its reserve.

What was saved earlier:

- A video that is in the picture index stays as it is. A video that never got there is read at the next start, as today, and now gets scene pictures. `evermatter backfill-media` gives them to the others.
- A recovery from Trash does not wait for scene pictures. The recovered video is read again, and can get them then.
- A recording stays as it is. An edit of its page does not change that, because its transcript has no times. `evermatter backfill-media --retime` transcribes it again and cuts it by topic.

The owner can switch each part off. The keys `video_scene_frames` and `semantic_segments` in the config file hold for the server and for the command line. An environment variable holds only for the process that has it: the command line does not read the service's `.env` file.

Speaker turns keep their setting. Their present part needs an account and accepted terms, an install does not prove that it works, and a pass without a graphics card can hold the queue for hours.

## Capabilities

### Modified Capabilities

- `video-scene-frames`: the default, and what it means for videos that are already saved.
- `semantic-video-segments`: the default, and what it means for recordings that are already saved.

## Impact

- **Code:** `embeddings.scene_frames_enabled`, `semantic_segments.semantic_segments_enabled`, `mode.flag_setting`, the recovery check in `governance/lifecycle.py` and the documentation.
- **Work at home:** one video adds at most 40 pictures (`EVERMATTER_MAX_VIDEO_KEYFRAMES`) of at most 1,280 pixels, with one page each. The topic cut embeds about one window for each spoken line, and again when the text of the pictures arrives or the page is edited. Both run in the background, one file at a time.
