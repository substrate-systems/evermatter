# Proposal

## Why

A person who shares a video link also asks what the video shows and how it sounds: the item on a shelf at 4:10, a slide, a comparison of two loudspeakers. `ingest-media-links` keeps a video's details, captions and comments as text. It downloads no video or audio, so these questions have no answer.

The service already reads an exact frame, an audio range and a spectrogram from a recording that it holds. Today the person must download the video by hand and upload it. Most people will not, so the reads stay unused for every shared link.

## What Changes

- A save of a video link may ask for the recording: `save_source` takes `recording: true` beside the link. The same call works on the first save and on a later one.
- On a personal server, the service then downloads the video with its audio, at most 1080 pixels high, in a short-lived child process.
- The recording becomes the original of a Source of its own, filed as an uploaded video is. Its page names the video's Source in a new field, `recording_of`, from the write that files it.
- `parts` gains a third entry, `recording`, with the five states that the other parts have. A `present` recording gives the path that `read_media` takes.
- The service checks free disk before it downloads, against the size that the site states.
- A `media-text` row offers its recording as data: the largest height, the largest size, and the name of the script runtime's settings when its formats need that runtime. The YouTube row gets these values.
- A new extra `recording` holds yt-dlp's solver scripts (`yt-dlp-ejs`) and the Deno runtime. Only the two recording steps of the child use them.
- The service joins the video stream and the audio stream with PyAV and re-encodes nothing. It installs no ffmpeg program.
- The recording is offered only where a person can remove a saved Source. One removal of the video's Source takes the recording with it.
- A recording takes its words from the captions that the video's Source holds. The service never transcribes such a video a second time.

## What stays the same

- A save without `recording: true` downloads no video or audio.
- The service uses no cookie, login, attestation token or paid access. It takes only what the site gives to anyone.
- A hosted or business deployment downloads no recording. Evermatter Cloud is not part of this change.
- A Source holds one original. The recording never replaces the captions file, and nothing overwrites a recording.
- The text step and the comments step of the child start no script runtime.
- The frame read, the audio read, previews, eviction, replicas and fixity do not change. They already work on any video Source.

## Reuse

Each new part starts from the closest existing one. The design lists the gap that each leaves.

- The child process, its limits and its protocol come from `ingest-media-links`.
- The job follows the comments job: a record for each address, phases and a lease. It needs no pointer write at the end.
- The recording is filed through the path that files a fetched original today. Its text comes through the step of the media worker that gives a recording the text of a transcript.
- The disk check is the one that admits an upload.
- The join extends the PyAV copy that `evermatter save` uses for one stream.
- The `recording_of` link is a row in the page-fields pack, with the removal value that `parent_media` gets.

The custom part is two child steps, one job kind, the join of two streams, one link field and one part state. The added upkeep is two packages that must move in step with yt-dlp, and a script runtime on each personal server.

## Capabilities

### Modified Capabilities

- `link-acquisition`: the request for a recording, the row's recording values, the two child steps and the script runtime, the disk check, the recording job and its bounds, the recording's Source and its link to the video, and the `recording` part.

## Impact

- Code: `link_providers.py`, `link_resolver_child.py`, `media_text.py`, `link_resolver.py`, `link_acquisition.py`, `link_comments.py`, `sources_by_url.py`, `public_tools.py`, `service_upgrade.py`, `page_fields.py`, `transcript_links.py`, `media_worker.py`, the filing in `add.py` and `client_artifacts.py`, and a new module for the recording job.
- Data: the `recording` values on the YouTube row in `link-providers.yaml`, and the `recording-of` row in `page-fields.yaml`. No stored-data migration.
- Packages: `yt-dlp-ejs` and `deno` in a new `recording` extra. The managed `standard` profile and the personal server images take it. Hosted and Cloud images do not.
- Dependency: `remove-saved-source` is released before this change is. The recording stays off on an install where removal is not offered.
- Dependency: `ingest-media-links` and `acquire-sources-from-links` archive before this change does, because this change modifies their requirements.
- Operations: a recording takes disk, and it reaches the owner's replica as any original does.
