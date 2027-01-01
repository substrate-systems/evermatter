## Why

A person who saves a video or a recording at home wants to find what was on the screen and where somebody spoke about a topic. Both parts are ready, but they are behind settings that nobody finds.

## What Changes

- **Scene pictures.** A personal server that searches pictures keeps one picture for each scene of a newly saved video, with the text on it, up to the limit of 40. Without the picture search, which the smaller installs leave out, it reads no scenes. Above the limit, the weakest changes of scene merge, so a long presentation can lose slides. The open change `keep-every-slide-change` covers that. Its proposal still calls scene pictures off by default; its spec follows this change.
- **Recordings by topic.** A personal server cuts a timed transcript by topic, so that a search leads to the part that speaks about it. The media worker writes times already, whatever the setting, so no recording has to be transcribed again for that.
- **Cells.** A Cloud or hosted cell still needs each setting. Its memory is bounded, and a cell that runs out of memory stops for its owner. Task 2.2 measures both parts in a cell and switches them on if the cell keeps its reserve.

What was saved earlier:

- **A video in the picture index** stays as it is. A video that never got there, or that has only the one vector of an early release, is read at the next start, as today, and now gets scene pictures.
- **A video that Evermatter moves, renames or recovers** is read again in the background, and its scene pictures are made anew at the new path. Until then its words find it, and what was on the screen does not. The old pictures go to Trash with their pages, so a change that somebody made on a page is kept there. In Sources and Evidence, where Evermatter lets nobody edit a page, they are deleted. Deleting a video deletes its scene pictures, as today, and a recovery makes new ones. A change on a page is lost then: a person who deletes a video means its pictures too. A video that somebody moves in a file manager counts as a new one, as today. A recovery from Trash does not wait for the scene pictures. A video in a restricted folder still waits for its picture vectors, as today: in a vault of files it stays hidden until `reconcile`.
- **A recording whose transcript has times** keeps its stored parts until the server embeds its page again. That happens when the page is edited, moved, renamed or recovered, when the owner rebuilds all search vectors, when another search model takes over, and, in the store, when a pass over the vault marks the page's vectors as owed. Then it is cut by topic. The move of a vault into the store keeps the stored parts.
- **A recording whose transcript has no times** comes from an old release or from text that somebody supplied. It stays as it is until it is transcribed again.
- **The commands.** In a vault of files, `evermatter backfill-media` makes the missing scene pictures, and `--retime` adds the times. A vault in the store refuses that command. There, `media.reprocess` transcribes one recording again, with times; scene pictures and a run over all files are still missing (task 2.3).

The owner can switch each part off for what comes next. What exists stays: a recording keeps its cut until its page is embedded again, and a video keeps its pictures until somebody deletes its `.frames` folder. The keys `video_scene_frames` and `semantic_segments` in the config file hold for the server and for the command line. An environment variable holds only for the process that has it: the command line does not read the service's `.env` file. While the config file cannot be read, both parts are off, because the file may say so.

Speaker turns keep their setting. Their present part needs an account and accepted terms, an install does not prove that it works, and a pass without a graphics card can hold the queue for hours.

## Capabilities

### Modified Capabilities

- `video-scene-frames`: the default, and what it means for videos that are already saved.
- `semantic-video-segments`: the default, and what it means for recordings that are already saved.

## Impact

- **Code:** `embeddings.scene_frames_enabled`, `semantic_segments.semantic_segments_enabled`, `mode.flag_setting`, the recovery check in `governance/lifecycle.py` and the documentation.
- **Work at home.** One video adds at most 40 pictures (`EVERMATTER_MAX_VIDEO_KEYFRAMES`) of at most 1,280 pixels, each with one page and one pass of text recognition. The topic cut embeds about one window for each spoken line, so a two-hour recording means more than a thousand windows. It runs again when the text of the pictures arrives, so a new video with pictures is cut twice, and whenever the page is embedded again. In a vault of files, the media process makes that second cut, with a text model of its own next to the server's.
- **Wait.** Both parts run in the background, one file at a time. While the server cuts a long recording, a note that is saved meanwhile in a vault in the store waits for its search vectors, and only its words find it until then. The recording itself waits in both kinds of vault. A search shares the processor with a cut. The standard text model answers it in a lane of its own; another model takes turns with the cut, so a search can wait for one batch. Task 2.1 measures the search time. In a vault of files, an ordinary save embeds its own note in the call, so it can wait for a few batches of a cut. The edit or move of a recording does not wait for its cut: the server queues it, and its next pass takes it, within about 5 minutes, or 15 in quiet mode. Four cases do wait, and for a long recording that is new and can be minutes: a change on the command line, a server without its file watcher, a recovery in a restricted folder, and the index work of other saves while `EVERMATTER_FAST_DURABLE_ACK` is on.
- **Quiet mode.** The second cut of a video is left out, so its parts follow the speech alone. A vault in the store embeds nothing in this mode, as before.
- **Limits.** On a computer without a graphics card, the two parts may take at most as long as the video itself, whatever its length: the pictures stop at 40, and the cut grows with the spoken lines. They may add at most 1 GB to the peak memory of the server and the media process together. Above that, the server makes the second cut with the model that it already has. Task 2.1 measures both on a one-hour video, and the wait.
