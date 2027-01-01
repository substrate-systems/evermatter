## Why

A person who saves a video at home wants to find what was on the screen, and to see it. The pictures of the scenes are ready for that, but they are behind a setting that nobody finds.

## What Changes

- A personal server keeps one picture for each scene of a newly saved video, with the text on it. The owner can switch it off, in the environment or in the config file.
- A Cloud cell still needs the setting, because its memory limit has not been measured with the scene pass.
- A video that was saved earlier stays as it is until its owner runs `evermatter backfill-media`. Its recovery from Trash no longer waits for pictures that nothing would make.

- A personal server cuts a recording by topic (`EVERMATTER_SEMANTIC_SEGMENTS`), so that a search leads to the part that speaks about it. A recording that is already embedded stays as it is until its page changes. A Cloud cell still needs the setting, for the same reason as above.
- Speaker turns (`EVERMATTER_DIARIZE`) are on where the owner installed the speaker part. That part stays a separate install, because each person has to accept the terms of its model.

## Capabilities

### Modified Capabilities

- `video-scene-frames`: the default, and what it means for videos that are already saved.
- `semantic-video-segments`: the default, and what it means for recordings that are already saved.
- `speaker-diarization`: the default where the speaker part is installed.

## Impact

`embeddings.scene_frames_enabled`, `semantic_segments.semantic_segments_enabled`, `extract._diarize_enabled`, `mode.flag_setting`, the recovery check in `governance/lifecycle.py` and the documentation. One video adds at most `EVERMATTER_MAX_VIDEO_KEYFRAMES` (40) pictures of at most 1,280 pixels, with one page each.
