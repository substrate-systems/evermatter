## Why

A person who saves a video at home wants to find what was on the screen, and to see it. The pictures of the scenes are ready for that, but they are behind a setting that nobody finds.

## What Changes

- A personal server keeps one picture for each scene of a newly saved video, with the text on it. The owner can switch it off, in the environment or in the config file.
- A Cloud cell still needs the setting, because its memory limit has not been measured with the scene pass.
- A video that was saved earlier stays as it is until its owner runs `evermatter backfill-media`. Its recovery from Trash no longer waits for pictures that nothing would make.

`EVERMATTER_SEMANTIC_SEGMENTS` stays off. Switching it on changes how every saved recording is cut for search, so all of them would be embedded again. Saved transcripts already carry their times without it.

## Capabilities

### Modified Capabilities

- `video-scene-frames`: the default, and what it means for videos that are already saved.

## Impact

`embeddings.scene_frames_enabled`, `mode.flag_setting`, the recovery check in `governance/lifecycle.py` and the documentation. One video adds at most `EVERMATTER_MAX_VIDEO_KEYFRAMES` (40) pictures of at most 1,280 pixels, with one page each.
