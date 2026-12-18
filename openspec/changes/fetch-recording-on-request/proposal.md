# Proposal

## Why

A saved video link keeps its words as text. Some questions need the recording itself:

- what the video shows at 4:10;
- how a passage sounds;
- who said something.

The service already reads frames and sound from a recording that it holds, and it already labels speakers in one. Today the person must download the video by hand and upload it. Most people will not, so these reads stay unused for every shared link.

## What Changes

- The `parts` request of `choose-video-text-parts` takes three more parts: `sound`, `video` and `speakers`.
- **Sound** or **video**: the sound alone, or the whole video at a height that the agent may choose.
- **Speakers:** who speaks when, with the labels that the service already has. When no sound is kept, the service fetches it first. A voice without a profile stays anonymous until the person says who it is.
- A sound or a video is the original of a Source of its own, kept with the video through `kept_with`. One removal takes both.
- A video's spoken words are kept once. A recording starts no speech recognition when the captions are in the language of the video, unless a call asks for the speakers.
- The service checks free disk before it downloads a recording.
- A new extra `recording` holds yt-dlp's solver scripts (`yt-dlp-ejs`) and the Deno runtime. Only the two recording steps of the child use them.
- The service joins the video stream and the audio stream with PyAV and re-encodes nothing. It installs no ffmpeg program.

A sound or a video is offered only where a person can remove a saved Source.

## What stays the same

- A save without `parts` downloads no sound or video.
- The service uses no cookie, login, attestation token or paid access. It takes only what the site gives to anyone.
- A hosted or business deployment fetches nothing from a video site.
- Nothing overwrites a recording.
- The text step and the comments step of the child start no script runtime.
- The media reads, speaker labels, previews, eviction, replicas and fixity do not change. They already work on any recording.

## Reuse

The design lists the gap that each existing piece leaves.

- The child process, its limits and its protocol come from `ingest-media-links`, and the recording job follows the shape of its comments job.
- Speaker labels are the media worker's own, asked for as `media.process` asks for them.
- The join extends the PyAV copy that `evermatter save` uses for one stream.

The custom part is two child steps, one job kind and the join of two streams. The added upkeep is two packages that must move in step with yt-dlp, and a script runtime on each personal server.

## Capabilities

### Modified Capabilities

- `link-acquisition`: the recording parts and their offer, the recording steps and the script runtime, the disk check, the recording job and its bounds, the recordings that are kept with a video, and speaker labels for a saved link.

## Impact

- Code: `link_providers.py`, `link_resolver_child.py`, `link_resolver.py`, `link_acquisition.py`, `sources_by_url.py`, `public_tools.py`, `service_upgrade.py`, `media_worker.py`, the filing in `add.py` and `client_artifacts.py`, and a new module for the recording job.
- Data: the three parts in `link-providers.yaml`, and `recording` on the YouTube row. No stored-data migration.
- Packages: `yt-dlp-ejs` and `deno` in a new `recording` extra. The managed `standard` profile and the personal server images take it. Hosted and Cloud images do not.
- Dependency: `choose-video-text-parts` is built and archived before this change.
- Dependency: `remove-saved-source` is released before a recording is offered. Task 1.2 extends it to recordings.
- Operations: a recording takes disk, and it reaches the owner's replica as any original does.
