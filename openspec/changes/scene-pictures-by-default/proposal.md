## Why

A person who saves a video or a recording at home wants to find what was on the screen and where somebody spoke about a topic. Both parts are ready, but they are behind settings that nobody finds.

## What Changes

- **Scene pictures.** A personal server keeps one picture for each scene of a newly saved video, with the text on it, up to the limit of 40. Above the limit, the weakest changes of scene merge, so a long presentation can lose slides. The open change `keep-every-slide-change` covers that. Its proposal still calls scene pictures off by default; its spec follows this change.
- **Recordings by topic.** A personal server cuts a timed transcript by topic, so that a search leads to the part that speaks about it. The media worker writes times already, whatever the setting, so no recording has to be transcribed again for that.
- **Cells.** A Cloud or hosted cell still needs each setting. Its memory is bounded, and a cell that runs out of memory stops for its owner. Task 2.2 measures both parts in a cell and switches them on if the cell keeps its reserve.

What was saved earlier:

- **A video in the picture index** stays as it is. A video that never got there is read at the next start, as today, and now gets scene pictures.
- **A recovery from Trash** does not wait for scene pictures. The recovered video is read again, and can get them then.
- **A recording whose transcript has times** keeps its stored parts, also when the server builds its search index again with the same search model. It is cut by topic when its page changes, or when another search model embeds everything again.
- **A recording whose transcript has no times** comes from an old release or from text that somebody supplied. It stays as it is until it is transcribed again.
- **The commands.** In a vault of files, `evermatter backfill-media` makes the missing scene pictures, and `--retime` adds the times. A vault in the store refuses that command, and has no other way to both yet (task 2.3).

The owner can switch each part off. The keys `video_scene_frames` and `semantic_segments` in the config file hold for the server and for the command line. An environment variable holds only for the process that has it: the command line does not read the service's `.env` file. While the config file cannot be read, both parts are off, because the file may say so.

Speaker turns keep their setting. Their present part needs an account and accepted terms, an install does not prove that it works, and a pass without a graphics card can hold the queue for hours.

## Capabilities

### Modified Capabilities

- `video-scene-frames`: the default, and what it means for videos that are already saved.
- `semantic-video-segments`: the default, and what it means for recordings that are already saved.

## Impact

- **Code:** `embeddings.scene_frames_enabled`, `semantic_segments.semantic_segments_enabled`, `mode.flag_setting`, the recovery check in `governance/lifecycle.py` and the documentation.
- **Work at home.** One video adds at most 40 pictures (`EVERMATTER_MAX_VIDEO_KEYFRAMES`) of at most 1,280 pixels, each with one page and one pass of text recognition. The topic cut embeds about one window for each spoken line, so a two-hour recording means more than a thousand windows. It runs again when the text of the pictures arrives or the page is edited. Both parts run in the background, one file at a time.
- **Limit.** For a one-hour video on a computer without a graphics card, the two parts may take at most as long as the video itself. Task 2.1 measures that.
