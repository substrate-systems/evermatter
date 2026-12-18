# Design

## Context

`ingest-media-links` files a video's details and captions as one Source, and its comments as a discussion page. It downloads no video or audio. Its design leaves the recording to a later change, "once a person can erase a Source".

The media reads need a file. `read_media` takes the vault path of an original. It returns an exact video frame, or the levels, the bands and a spectrogram of an audio range. Both reads restore an evicted original in the background. A Source's page describes exactly one original.

`evermatter save` already downloads a video on a person's device with yt-dlp, for the sites whose row keeps the original. It takes only a single file that already holds video and audio, because it cannot join two streams. It files the video with its captions as supplied text.

yt-dlp's documentation, read on 2026-12-18, says what a YouTube format download needs now:

- A JavaScript runtime and the solver scripts of the `yt-dlp-ejs` package. The site's player script computes each stream address, and yt-dlp runs that script in the runtime.
- Deno is the recommended runtime and the only one that yt-dlp enables by default. yt-dlp runs it without file or network access, and offers a JIT-less mode.
- The solver scripts must be the exact version that the installed yt-dlp names. yt-dlp ignores any other version.
- yt-dlp joins separate video and audio streams only with an ffmpeg program. Without one, it can still download each stream as its own file.
- A proof-of-origin token is required for some clients and formats. yt-dlp cannot make one, and it uses by default the clients that need none.

A format check of a public video passed with no login and no token. It downloaded nothing, so task 1.1 still proves the download, the join and the limits.

Load target: one person's server. A vault runs one recording download at a time and holds at most three open recording jobs.

## Shapes considered

- **Read through.** Keep no file, and ask the site for the bytes of each frame or audio range. A stream address expires, and each read needs the site and the runtime. No later read can repeat an answer after the video changes or goes. A claim about a frame would trace to nothing.
- **Keep only what was derived.** Download, keep scene frames and audio measurements, and discard the file. A person's question names its own second, and the exact-frame read and the lossless excerpt need the original. An owner who wants this later gets it from `add-original-retention-choice`.
- **The person's device fetches.** This is `evermatter save` today. A chat app on a phone has no terminal, and this is the manual step that the person skips.
- **Fetch once, on request, into an ordinary video Source.** Every media feature works on it unchanged. Each frame traces to stored bytes with a digest. This is the choice.

## Goals and non-goals

Goals:

- One request to an agent brings the recording. No person downloads, uploads or runs a command.
- The existing frame, audio-range and spectrogram reads work on it with no change.
- The saved video reads as one thing: its text, its comments and its recording, each with a state.
- Each failure says what happened and what to do next.
- A second platform is a row and a test.

Non-goals:

- A recording on every save, or a rule that decides which question needs one. The agent decides.
- A choice of quality in the request, an audio-only recording, or a second recording of one address.
- Playlists, channels and live streams.
- Cloud, hosted and business deployments.
- Keeping a recording in step with a video that changes.
- Any change to how removal works. `remove-saved-source` owns that.

## Decisions

### D1. The recording is a Source of its own

The plain shape attaches the recording to the video's Source as a second file. That shape does not fit. A page describes one original, and the video's Source already holds the captions file. Frames, previews, the pool, eviction, replicas, fixity and removal each find a recording as the original of a Source. A second original on one Source would change every one of them.

So the recording is the original of a second Source, filed as an uploaded video is. No media read changes. The recording's Source names the video's Source (D2), `parts` lists it beside the captions and the comments (D10), and one removal takes both. The agent sees one saved video.

In this text, the recording's Source is the Source that keeps the file. The video's Source is the newest live Source of the address that holds the captions. When none holds captions, it is the newest live one that holds the details.

### D2. The link from the recording to the video, and what removal must give

`recording_of` is a new row in the page-fields pack. It has `role: pointer` and `carries: page-link`, and it names one page. The recording's page carries it and names the video's Source. The write that files the recording also writes the link, as a save with `discussion` already writes that link in its filing write. The field has a `writer` of its own, a new value `recording` in that closed set, so only the recording job changes it.

One sentence must hold on every path: **a kept recording names its video's Source from the write that files it, and it goes when that Source is removed.**

The other direction, a `recording` pointer on the video's Source, was considered and dropped, although `ingest-media-links` D6 expected that shape. It needs a second write, so a stop or a removal between the two writes leaves a recording that nothing names. The pointer write of the comments job fills only an empty field. A removal of the recording alone would therefore leave an old pointer that hides the next recording. Nothing needs the second pointer, because a lookup of the address already finds the recording.

The row carries `erase: with-parent`, the value that `remove-saved-source` gives to `parent_media`. A page with this value goes with the page that it names.

This change needs six things from `remove-saved-source`. It designs none of them:

1. `sources.remove` takes a Source with its original.
2. A Source whose `recording_of` names the removed Source goes too, with its original, its frames and its previews, also when one of the two pages is in Trash. Removal reads the link from the stored pages in its commit, not from an index that can lag. The recording's page can also name the same Source in `text_from`. The page then goes, and is not only cleared.
3. Removal closes an open job for the removed address. The store refuses a filing by a job that started before the removal, in the commit of that filing.
4. The registry of places in the state directory takes one more entry, of kind `clear`: the folder of a recording job, open or closed. The place is clear only after the child that writes into it has ended.
5. One function says whether removal is offered on this install.
6. Removal of a recording's Source alone does not close or refuse the comments job of its video, although both hold one address.

That design may still change. Task 1.2 compares these six points with what was released, before any other work.

### D3. The request

`save_source` takes one more argument, `recording: true`, on a call that is only a link. A save of the link is already the call that brings a missing part (`ingest-media-links` D8). The same call therefore serves "save this, with the video" and "now get the video", and the agent learns one operation.

The service does not fetch a recording on every save. It takes disk and time, and it puts more load on the site than a read of text. No rule in Evermatter decides which question needs the picture or the sound. The reply of a plain save lists `recording` as `not_fetched` and names the call that fetches it. The agent decides.

On a link whose row offers no recording, the save runs as it does without the argument. The reply says that this site has no recording part. With content, files or an upload, the service refuses the call, and the error says to send the link alone.

A recording job has no ref of its own. Its state is the `recording` part, in the save reply, the acquisition ref and `sources.by_url`.

### D4. Where the recording is offered

The service starts a recording job only when all of these hold:

- The deployment column is `personal`, and the row is `on` there after the owner's override.
- The row carries `recording`.
- Removal is offered on this install (D2, point 5). Today's removal design offers it on a personal server in store mode with an owner sign-in.
- For a row that needs the script runtime, the `recording` extra is installed, and its solver scripts match the installed yt-dlp.

When one does not hold, the part reads `not_fetched` with that reason. No download starts. The pack check refuses `recording` on a row whose route is not `media-text`. The existing check already refuses a `media-text` row that is `on` outside `personal`.

### D5. The row offers the recording as data

A `media-text` row may carry `recording`, with three values:

```yaml
recording: {max_height: 1080, max_bytes: 8589934592, script_runtime: youtube-ejs}
```

- `max_height` is the largest video height in pixels. A request cannot raise it.
- `max_bytes` is the largest stored recording. The row's own `max_bytes` bounds the text document, and its ceiling follows a Cloud limit, so it cannot serve here.
- `script_runtime` says that the row's formats need the script runtime. Its value is the name under which yt-dlp takes the runtime's settings for this extractor, such as the JIT-less mode. A row without it starts no runtime. The name is in the row, so no code names a platform.

The height is 1080. It shows a slide or a label clearly, and a larger height multiplies the disk that each recording takes. One value keeps one recording for each address. A second quality would be a second original, or an overwrite. A person who has the file in a better quality can still upload it as a Source of its own.

### D6. The two recording steps of the child

The child gets two more steps in the same module and protocol: `formats` and `recording`.

- `formats` reads which formats the site gives, chooses (D7), and returns the choice: the format ids, the height, the codecs, the duration, and the size that the site states. It marks a size as stated, estimated or unknown. It also returns one fact from the resolver's own data: the video is live.
- `recording` downloads exactly those formats into the folder of the job. It writes its progress to a file that the parent reads. It continues partial files that are already there.

Closest existing option: the `text` and `comments` steps. Gap: they turn the script runtime off and skip the stream manifests, and their file limit fits a small answer. So the format list needs its own step, with the runtime on.

Containment is as today: one extractor, no plug-in, no configuration, no cookie, no cache, a scrubbed environment, resource limits, and its own process group. The recording steps add:

- **The script runtime.** The parent finds the Deno program in the installed `deno` package and passes its path. The child's environment still holds no `PATH`. yt-dlp starts Deno without file or network access. The child asks for JIT-less mode under the name that the row gives.
- **The site's script is untrusted code.** Three walls hold it: Deno's permissions, the child's environment and limits, and the kill of the whole process group at the time limit and at a service stop.
- **No child without its service.** The parent keeps the child's input open during a recording step. When the input closes, the child ends itself and its process group. A crash of the service so leaves no child beside the one that the next start runs. The `text` and `comments` steps have the same gap today, for a short read. This change leaves them as they are.
- **No code from the network.** The solver scripts come only from the installed package. yt-dlp's remote components stay off.
- **No token and no sign-in.** The child carries no proof-of-origin token provider. When the site gives no format without a token, a sign-in or a payment, the step ends and the part says so.
- **The file limit** of the `recording` step is the admitted size (D8).

The player script is what every visitor's browser runs to play the video. Running it is not a login, and it answers no attestation. `ingest-media-links` already forbids solving a bot check, and that rule stays.

### D7. The formats and the join

The `formats` step takes the best video at or below `max_height`, and the best audio of the original recording. A site may offer the same video with dubs in other languages, and a dub would replace the voices that a question is about. yt-dlp marks a track as the original or as the site's default. It marks no track as a dub. So the step takes the track marked as the original, then the default one, then the best of the rest. The recording's page says which of the three it took, and gives the track's language or says that the site states none. For the second and the third, the page says that the track can be a dub. The audio has no cap of its own: it is small beside the video, and the audio read depends on it. When the site gives one file with both, the step takes that file.

Closest existing option: the selector of `evermatter save`, which takes one file with audio and joins nothing. Gap: a site gives such files only at low heights.

The `recording` step downloads each chosen format as its own file, so yt-dlp needs no ffmpeg program. The job joins the two files with PyAV: it copies the packets of both into one container and re-encodes nothing. Closest existing option: the PyAV copy in `link_save.py`, which turns one transport stream into MP4. Gap: it takes one input.

The `formats` step prefers a pair of streams that one container holds, among the containers that the media reads accept. When no such pair exists, the part reads `failed` and says so. The job never re-encodes, because a re-encoded file is no longer the site's copy.

An ffmpeg program loses because PyAV is already installed and makes this copy. The program would be one more binary to install, pin and update on each platform, and nothing here needs it.

### D8. The disk check

Closest existing option: `media_capacity.require_room`, which admits an upload before its ticket is issued. It refuses with the free space, the floor and the size. Gap: an upload states its size, and a recording has none until `formats` answers.

- The request checks at once that free space is above the floor. A full disk answers in the first reply.
- After `formats`, the job asks for room for everything that it will write at the peak: the two streams, the joined file and the stored original. No byte of the recording is on disk before this.
- For an estimated size, the job adds the margin that `evermatter save` uses. For an unknown size, it asks for `max_bytes`.
- When there is no room, the job first clears the kept folders of other addresses (D9), and then checks again.
- A stated size above `max_bytes`, or above the largest file that the service accepts, ends the job before the download.
- The child stops at the admitted size. The part then says that the site gave more than it stated.

### D9. The recording job

Closest existing option: the comments job. It has a record for each canonical address, phases, a lease with a heartbeat and adoption at start. It has its own lane. Gap: its work is one read and one small file.

The recording job is a third kind in the same record store. It writes each phase to its record before the phase starts:

1. **Source.** Look up the Sources of the address. When a kept recording is among them, set its link when it needs one (below), and end. Otherwise choose the video's Source. While the text save of the address is still queued, the job waits, as the comments job does. When that save failed and no Source exists, the job ends `failed` and says to save the link again.
2. **Formats.** Run the `formats` step, then the disk check.
3. **Download.** Run the `recording` step. Partial files stay in the folder, and yt-dlp continues them.
4. **Join.** Join the streams. Check that the file opens, holds video and audio, and lasts as long as the site states. Take its digest.
5. **File.** Look up the address once more, and go to phase 6 when a kept recording is there. Otherwise hold the file and file it with `recording_of` through the background write path. The commit checks that the named Source is still there.
6. **Clear.** Delete the folder.

A recording of an address is a Source of that address whose page carries `recording_of`. The lookup is the one by address that a save already makes, and it sees a committed filing at once. When it cannot answer, the job waits and asks again, as the comments job does. No step needs the job's record to find a filed recording.

**The identity of the filing.** It is `link-recording:`, the job id and the file id of the hold, as the comments job has it. The job id comes from the address, so without the file id a new recording after a removal would get the old answer. A filing today can answer with an earlier Source that keeps the same bytes, and write nothing. A recording's filing does not take that answer, because the earlier page names no video. It files its own page, as an owner-only capture does today. Removal already keeps bytes that another Source holds.

**The link of a filed recording.** The link can go out of date in two ways. The person moves the video's Source to Trash and saves the link again, or captions arrive later as a second Source. So each save of the link compares the link with the video's Source as D1 defines it. When they differ, the save opens the job, and phase 1 writes the link. No download starts. This repair needs no `recording` extra, so only the first three conditions of D4 apply to it. The write is one background pointer write, and it is refused when the Source that it would name is gone. The old link then stays.

**Each path against the sentence of D2:**

| Path | What happens |
|---|---|
| First run | The recording and its link land in one commit. |
| A stop before that commit | Nothing is filed. The next start continues at the recorded phase. |
| A stop after that commit | The same identity returns the first Source. When the hold has expired, the lookup of phase 5 finds it. |
| A job that ends `failed` | No step after the commit can fail the job. When the answer to the filing never arrived, the recording can be there. The part and the next request read it from the stored pages, not from the record. |
| Removal of the video's Source in phases 1 to 4 | Removal closes the record. The job watches its record during each step, ends its child, deletes the folder and files nothing. |
| Removal during phase 5 | The store orders the two commits. After the removal, the filing is refused. Before it, the set has changed, so the confirmation shows the new set with the recording. |
| Removal in phase 6, or later | The recording goes by its link. |
| A repeated request | Phase 1 finds the recording. Nothing is downloaded. |
| Removal of the recording alone | No page names it, so no link is left over. The part reads `not_fetched`. A new request opens a job with a new hold and so a new identity. |

**The writer.** Phases 2 to 4 and 6 take no writer and no vault lock. The filing and the link are short writes through the background write path that the comments job uses. A busy or queued store is retried, as that job does.

**A restart.** The next start adopts the job at its recorded phase. A second request for the address joins the open job.

**Bounds.** One recording job runs at a time, in its own lane. It never takes the place of a save or of a comments job. A vault holds at most three open recording jobs. The job ends a download that stays below the least rate that `evermatter save` already allows, and at an overall time limit. After an HTTP 429 it starts no new step.

**What a closed job leaves.** A job that ends for a site or a network that stopped answering, a slow download, the time limit or a store that did not answer keeps its folder for one day. The next request continues from those files when the `formats` step makes the same choice, and clears them otherwise. Every other end clears the folder at once. A service stop does not close the job.

### D10. The recording's Source, and the state of the part

**Filing.** The recording's Source takes the title of the video and the row's source kind. It takes the protection, the domain and the projects of the video's Source. A video that is not public gets `raw_protection`, as its captions do.

**Text.** Closest existing option: the media worker can give a recording the text of a transcript in place of speech recognition, and name it in `text_from`. It accepts 4,194,304 characters, and supplied text ends at 100,000. Gap: it takes only a subtitles file, and it finds the file by a comparison of speech samples. Captions from a link are a text file, and here the link already names the page. Three small changes to that step close the gap:

1. When a recording's page carries `recording_of`, and the named Source holds captions, the worker takes that text. It asks for no subtitles type and takes no sample. It writes `transcripts` and `text_from`, and records no comparison.
2. This step runs before the checks that skip a comparison for a server default, such as speaker labels on every recording. A person's own request to transcribe again still transcribes. While the captions file still waits for its own text, the job waits too.
3. When the named Source holds captions that cannot serve, the worker publishes no text and starts no speech recognition. The captions are then over the limit, or the two pages have different readers. The recording's page says that the words are in the video's Source.

One path serves short and long captions, and the filing supplies no text. The existing recheck before publication stays: the captions page is unchanged, and both pages have the same readers. A person who removes the link in `transcripts` asks for a transcription, as today. A video without captions is transcribed as an uploaded video is, and so gets its words. When captions come later, the transcript stays.

**Provenance.** The recording's page states the canonical address, the date of the download, and the resolver with its version. It states the height, the two codecs, the choice of the audio track (D7), and whether the service joined two streams. It says that the file is the site's own encoding, not the uploader's master. The link record carries these facts, and page-fields rows of the role `provenance` publish them, as they publish the uploader today. The original keeps its digest as every original does.

**The part.** `recording` takes the five states that the other parts have:

| State | When | What it carries |
|---|---|---|
| `present` | A recording of the address keeps its original, on disk or on a replica | the page, the path for `read_media`, the height, the duration |
| `pending` | A recording job is open | the phase; in the download, the bytes that arrived and the size that the site states |
| `failed` | A job closed without a recording, and an action or a later try can change that | the reason and the next step |
| `unavailable` | The resolver's own data says that the video is live, so no recording exists yet | the reason, and to ask again after it has ended |
| `not_fetched` | Nobody asked, the recording is not offered here, it was removed, or the caller may not read the page | the reason and the call that fetches it, when one exists |

Each failure names its cause and its next step:

| Cause | The part says | Next step |
|---|---|---|
| Too little free disk | the free space, the floor and the size needed | free space, or remove a recording, then ask again |
| Larger than the limit | the stated size and the limit | none by this call; add the file in the chat or the app as a Source of its own, because `evermatter save --file` stops at an address that is saved |
| HTTP 429, a 5xx status, or no network | that the site did not answer now | ask again later |
| Any other answer of the extractor, also when it gives only protected formats | the neutral reason of `ingest-media-links` | ask again later; diagnostics hold the extractor's message |
| Too slow, or the time limit | how far the download came | ask again within a day to continue from there |
| No pair of streams fits one container | that the streams cannot be joined without re-encoding | none by this call |
| The file does not match the stated duration | that the download was not whole | ask again |
| The packages are missing or do not match | the extra to install or upgrade | install, then ask again |
| Removal is not offered here | that this install keeps no recording until it can remove one | none on this install |
| Three jobs are already open | that three recordings are waiting | ask again when one ends |

The service cannot tell a private video, a sign-in wall and a block apart, as `ingest-media-links` found. Protected formats prove nothing about the video either: yt-dlp names them as a possible experiment on one session. So the service gives one neutral reason for all of them and guesses nothing.

A request opens one new job in every state except `present` and `pending`, also after `unavailable`.

**The recording is not the video's text.** The recording's Source carries the canonical address. One filter in the lookup by address keeps each Source with `recording_of` apart, before the limit on the list applies. So the earlier-save check, the `captions` part, the comments job and the list in `sources.by_url` never take it for the video's Source. `sources.by_url` gives it in `parts`. A save of a video whose captions were not read therefore reads them again.

**What the agent is told.** The skill and the tool text say three things. Ask for the recording when the person's question needs the picture or the sound. Pass the path of the `present` part to `read_media`. Cite the recording's Source for what a frame shows, and the video's Source for what was said.

### D11. The packages and their licences

| Package | Use | Licence, as its publisher states it |
|---|---|---|
| `yt-dlp` (already in `link`) | the resolver | Unlicense |
| `yt-dlp-ejs` | the solver scripts | Unlicense, with bundled parts under MIT and ISC |
| `deno` | the script runtime, as a program inside a Python package | MIT |
| `av` (already in `link`) | the join | BSD-3-Clause for PyAV itself; see below |

This change adds none of these: the `yt-dlp[default]` extra, which pulls a GPL library; an ffmpeg program; a proof-of-origin token provider; any yt-dlp plug-in.

**Old debt, not changed here.** The published `av` wheel that the lock file names bundles libx264 and libx265, and their projects publish both under the GPL. The `link` extra and the frame reader already install that wheel. So this change claims nothing about the licences of the whole installed set. Its proof covers the two new packages.

The new extra `recording` holds `yt-dlp-ejs` and `deno`. The lock file pins `yt-dlp-ejs` to the version that the locked yt-dlp names. An upgrade of one without the other would stop every recording. So the service compares the two versions before a recording step and reports a mismatch (D4).

The managed `standard` profile and the personal server images take the extra, so the person installs nothing by hand. Hosted and Cloud images do not take it.

### D12. Outside this change

- **The page numbers of a long scanned document.** That work maps a printed page number to a page of a document Source. It shares no part with this change: no fetch, no job, no pack row and no child. It also does not wait for removal, and this change does. It is a change of its own on document reads.
- **A photo at native resolution after its original was evicted.** The image view and the eviction restore own that read. It concerns every photo, not a link. This change relies on the restore that the frame read and the audio read already have, and changes neither.
- **Other platforms.** Each is a row with `recording` and a test, after its text route is tested.

## Risks

- **Terms.** YouTube's terms do not permit a download without permission. The owner of a personal server accepts that for their own use. This weighs more than a read of text, so the recording needs its own request, and an override turns the row off.
- **A link that nothing checks.** The removal of a recording rests on `recording_of`. Task 7.4 runs each path of the table in D9.
- **The site closes the door.** The site may ask for a token or a sign-in for more formats. The recording then reads `failed` with the neutral reason, and the text and the comments still work. Task 1.1 checks today's state before the build.
- **Untrusted script.** The player script runs in Deno inside the child. A flaw in Deno's permissions would be held by the child's environment, its limits and its process group. The child holds no Evermatter secret.
- **Memory limit.** A script engine reserves a large address range. The child's address-space limit may stop it. Task 1.1 measures the recording steps and sets their limit.
- **Disk.** A recording is large. The check before the download, the row's limit and the cap on open jobs bound it. A folder that waits for a second try goes after one day. Removal and the eviction worker give space back.
- **Replica cost.** A recording reaches the owner's replica as any original does. Each one then takes paid space there.
- **A removal design that changes.** D2 lists what this change needs. Task 1.2 checks it.
- **A lossy copy.** The site's audio and video are lossy encodings. The audio read already states the codec, and the page states the source, so an agent can say how far a judgement of sound goes.
- **Upkeep.** The solver scripts, the runtime and yt-dlp move together. A site change can stop recordings until the next Evermatter release.
