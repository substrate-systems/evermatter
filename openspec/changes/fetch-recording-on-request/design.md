# Design

## Context

`ingest-media-links` keeps the text of a saved video. It downloads no sound and no video, and leaves them to a later change, "once a person can erase a Source". `choose-video-text-parts` adds one request, `parts`, to `save_source`, and defines its rules, its states, its sentence and the pages that are kept with a video. This change adds three parts to that request: `sound`, `video` and `speakers`.

The media reads need a file. `read_media` takes the vault path of an original. It returns sampled frames of a range, one exact frame, or the levels, the bands and a spectrogram of a range of sound. A Source's page describes exactly one original.

yt-dlp's documentation, read on 2026-12-18, says what a YouTube format download needs now:

- A JavaScript runtime and the solver scripts of the `yt-dlp-ejs` package. The site's player script computes each stream address, and yt-dlp runs that script in the runtime.
- Deno is the recommended runtime and the only one that yt-dlp enables by default. yt-dlp runs it without file or network access, and offers a JIT-less mode.
- The solver scripts must match the installed yt-dlp. It compares the first two numbers of their version and then the hash of each script, and uses no script that differs.
- yt-dlp joins two streams, or fetches only a range of one, with an ffmpeg program. Without one, it can still download each stream whole as its own file.
- A proof-of-origin token is required for some clients and formats. yt-dlp cannot make one, and it uses by default the clients that need none.

Load target: one person's server. A vault runs one recording download at a time and holds at most three open recording jobs.

**Names.** *Part*, *words*, *video's Source*, *kept page* and *text job* have the meaning that `choose-video-text-parts` gives them. A *recording* is a kept file: the sound alone, or the whole video. A *recording job* fetches a recording.

## Shapes considered

- **Read through.** Keep no file, and ask the site for the bytes of each frame or range. A stream address expires, and no later read can repeat an answer after the video changes or goes.
- **Keep only what was derived.** A person's question names its own second, and the exact frame needs the original. An owner who wants this later gets it from `add-original-retention-choice`.
- **The person's device fetches.** This is `evermatter save` today. A chat app on a phone has no terminal.
- **Fetch once, on request, into an ordinary Source.** Every media feature works on it unchanged, and each frame traces to stored bytes. This is the choice.

## Goals and non-goals

Goals:

- An agent gets the sound, the picture or the speakers of one saved video with the request that it already knows.
- The existing media reads and speaker labels work on a recording with no change.
- Each failure says what happened and what to do next.
- A second platform is a row and a test.

Non-goals:

- A recording on every save, or a rule that decides which question needs one. The agent decides.
- A dubbed sound track, a playlist, a channel or a live stream.
- A fetch on Cloud, hosted and business deployments (D12).
- Keeping a part in step with a video that changes.
- The removal of a Source itself. This change only extends it to recordings (D2).

## Decisions

### D1. A recording is a Source of its own

A second original on the video's Source does not fit. Frames, previews, the pool, eviction, replicas, fixity and removal each find a recording as the one original of a Source, so each would change.

So a recording is the original of a Source of its own, filed as an uploaded video or sound is. Its page is a kept page of the video (D2), and one removal takes both.

### D2. The removal of a recording

A recording is a kept page. `choose-video-text-parts` defines `kept_with`, its lookup, its search rule, its correction and its removal, also the removal of one kept page alone. One sentence must hold on every path here: **a kept file names its video's Source from the write that files it, and it goes when that Source is removed.**

`remove-saved-source` already takes a page with its original, its frames and its previews, also from Trash. Task 1.2 of this change extends it by three points. While that change is not released, the task edits its design, spec and tasks. After that, it changes the released behaviour.

1. Removal treats an open recording job of the removed address as it treats a comments job. It closes the job, and the store refuses a filing by a job that started before the removal, in the commit of that filing.
2. The registry of places in the state directory takes one more entry, of kind `clear`: the folder of a recording job, open or closed. The place is clear only after the child that writes into it has ended.
3. One function says whether this install offers removal. The operation and the parts of this change both ask it.

### D3. The three parts

| Part | What it brings | Limits that a call may give |
|---|---|---|
| `sound` | the sound alone | none |
| `video` | the whole video with its sound | `max_height` |
| `speakers` | who speaks when | none (D11) |

```
save_source(title, url, parts=["speakers"])
save_source(title, url, parts=[{"part": "video", "max_height": 720}])
```

The lists that the pack and the row already have take these entries:

```yaml
# top of the pack, under parts
  sound: []
  video: [max_height]
  speakers: []

# the YouTube row, under parts
  sound: {}
  video: {height: 1080, max_height: 2160}
  speakers: {}
# the YouTube row
recording: {max_bytes: 8589934592, script_runtime: youtube-ejs}
```

- `height` is the default. It shows a slide or a label clearly, and a larger height multiplies the disk that a recording takes.
- `max_bytes` is the largest recording. The row's own `max_bytes` bounds the text document, and its ceiling follows a Cloud limit, so it cannot serve here.
- `script_runtime` is the name under which yt-dlp takes the runtime's settings for this extractor. A row without it starts no runtime. The name is in the row, so no code names a platform.
- The pack check refuses one of these parts on a row without `recording`.

**Where they are offered.** A recording needs a fetch that keeps a media file. The service starts that fetch only where it reads the row's text today, and only when these hold too:

- Removal is offered on this install (D2, point 3). Today's removal design offers it on a personal server in store mode with an owner sign-in.
- For a row that needs the script runtime, the `recording` extra is installed, and its solver scripts match the installed yt-dlp.

Speaker labels on a recording that is already kept fetch nothing. They need only the diarization setup of the server.

When a condition does not hold, the part reads `not_fetched` with that reason, and no download starts.

### D4. The steps of the child

The `text` and `comments` steps keep their limits and start no script runtime.

The child gets two more steps in the same module and protocol:

- `formats` reads which formats the site gives, chooses (D5), and returns the choice: the format ids, the height, the codecs, the duration, and the size that the site states. It marks a size as stated, estimated or unknown. It also returns one fact from the resolver's own data: the video is live.
- `recording` downloads exactly those formats into the folder of the job. It writes its progress to a file that the parent reads. It continues partial files that are already there.

Closest existing option: the `text` step. Gap: it turns the script runtime off and skips the stream manifests, and its file limit fits a small answer.

Containment is as today: one extractor, no plug-in, no configuration, no cookie, no cache, a scrubbed environment, resource limits, and its own process group. The two recording steps add:

- **The script runtime.** The parent finds the Deno program in the installed `deno` package and passes its path. The child's environment still holds no `PATH`. The child asks for JIT-less mode under the name that the row gives.
- **The site's script is untrusted code.** Three walls hold it: Deno's permissions, the child's environment and limits, and the kill of the whole process group at the time limit and at a service stop.
- **No child without its service.** The parent keeps the child's input open during a recording step. When the input closes, the child ends itself and its process group. The `text` and `comments` steps have the same gap today, for a short read. This change leaves them as they are.
- **No code from the network.** The solver scripts come only from the installed package. yt-dlp's remote components stay off.
- **No token and no sign-in.** When the site gives no format without a token, a sign-in or a payment, the step ends and the part says so.

The player script is what every visitor's browser runs to play the video. Running it is not a login, and it answers no attestation. `ingest-media-links` already forbids solving a bot check, and that rule stays.

### D5. The formats and the join

For `video`, the `formats` step takes the best video at or below the asked height, and the best sound. For `sound`, it takes the best sound alone.

A site may offer the same video with dubs in other languages, and a dub would replace the voices that a question is about. yt-dlp marks a track as the original or as the site's default. It marks no track as a dub. So the step takes the track marked as the original, then the default one, then the best of the rest. The recording's page says which of the three it took, with the track's language or that the site states none. For the second and the third, the page says that the track can be a dub.

The `recording` step downloads each chosen format as its own file, so yt-dlp needs no ffmpeg program. The job then copies the packets into one container with PyAV and re-encodes nothing. Sound alone goes through the same copy into a container that the media reads take for sound. A site's own container can have a name that they take for a video. Closest existing option: the PyAV copy in `link_save.py`. Gap: it takes one input and writes only MP4.

The `formats` step prefers streams that one container holds, among the containers that the media reads accept. When no such pair exists, the part reads `failed` and says so. The job never re-encodes, because a re-encoded file is no longer the site's copy.

PyAV is already installed. An ffmpeg program would be one more binary to install, pin and update on each platform.

### D6. The disk check

Closest existing option: `media_capacity.require_room`, which admits an upload before its ticket is issued. Gap: an upload states its size, and a recording has none until `formats` answers.

- The request checks at once that free space is above the floor. A full disk answers in the first reply.
- After `formats`, the job asks for room for everything that it will write at the peak: each stream, the copied file and the stored original. No byte of the recording is on disk before this.
- For an estimated size, the job adds the margin that `evermatter save` uses. For an unknown size, it asks for `max_bytes`.
- When there is no room, the job first clears the kept folders of other addresses (D7), and then checks again.
- A stated size above `max_bytes`, or above the largest file that the service accepts, ends the job before the download.
- The child stops at the admitted size. The part then says that the site gave more than it stated.

### D7. The recording job

Closest existing option: the comments job. It has a record for each canonical address, phases, a lease with a heartbeat and adoption at start. Gap: its work is one read and one small file.

The recording job is a third kind in the same record store, with a lane of its own. Its record lists the parts that are wanted from it: `sound`, `video` with a height, and `speakers`. A later request for the address adds to the list of the open job. The job writes each phase to its record before the phase starts:

1. **Source.** Look up the Sources of the address. Strike each wanted part that a kept recording answers. When `speakers` is wanted and a recording is kept, hand it to the media worker (D11). End when nothing is left. Otherwise choose one file to fetch: the whole video when it is wanted, else the sound. While the text save of the address is queued, the job waits. When that save failed and no Source exists, the job ends `failed` and says to save the link again.
2. **Formats.** Run the `formats` step. Strike the video when the site gives no greater height than a kept one has. Then check the disk.
3. **Download.** Run the `recording` step. Partial files stay in the folder, and yt-dlp continues them.
4. **Join.** Copy the streams into one file. Check that it opens, holds what was asked, and lasts as long as the site states. Take its digest.
5. **File.** Look up the address once more, and go to phase 6 when a kept recording now answers. Otherwise hold the file, and file it as a kept page through the background write path.
6. **Clear.** Delete the folder. Go back to phase 1 while the list holds a part that has not been tried.

The lookup sees a committed filing at once. When it cannot answer, the job waits and asks again.

**The identity of the filing.** It is `link-recording:`, the job id and the file id of the hold, as the comments job has it. Without the file id, a new recording after a removal would get the old answer. A filing today can answer with an earlier Source that keeps the same bytes, and write nothing. A recording's filing does not take that answer, because the earlier page names no video. Removal already keeps bytes that another Source holds.

**Each path against the sentence of D2** (task 3.5 runs them):

| Path | What happens |
|---|---|
| First run, for the sound or for the video | The recording and its link land in one commit. |
| The video after the sound, or a greater height | A second recording, with its own link in its own commit. Nothing is replaced. |
| A stop before that commit | Nothing is filed. The next start continues at the recorded phase. |
| A stop after that commit | The same identity returns the first Source. When the hold has expired, the lookup of phase 5 finds it. |
| A job that ends `failed` | No step after the commit can fail the fetch. When the answer to the filing never arrived, the part and the next request still find the recording in the stored pages. |
| Removal of the video's Source in phases 1 to 4 | Removal closes the record. The job ends its child, deletes the folder and files nothing. |
| Removal during phase 5 | The store orders the two commits. After the removal, the filing is refused. Before it, the set has changed, so the confirmation shows the new set. |
| Removal in phase 6, or later | Every recording goes by its link. |
| Removal while the speakers are worked out | The recording's page is gone, so the media worker has no page to write and drops its result. |
| Removal of one recording alone | The other one stays with its own link. The words or labels that the removed page held go with it. |
| A repeated request | Phase 1 finds the recording. Nothing is downloaded. |

**The writer.** Phases 2 to 4 and 6 take no writer and no vault lock. The filing is one short background write. A busy or queued store is retried.

**Bounds.** One recording job runs at a time, and never takes the place of a save or of a text job. A vault holds at most three open recording jobs. The job ends a download that stays below the least rate that `evermatter save` already allows, and at an overall time limit. After an HTTP 429 it starts no new step.

**What a closed job leaves.** A job keeps its folder for one day when it ends for one of these: the site, the network or the store stopped answering, the download was slow, or the time limit came. The next request continues from those files when the `formats` step makes the same choice, and clears them otherwise. Every other end clears the folder at once. A service stop does not close the job.

### D8. What a reply says for a recording

The rules for the sentence, the states and `more` are those of `choose-video-text-parts`. These are the sentences for the three parts:

| What happened | The sentence |
|---|---|
| The sound is being fetched | "The sound of the video is on its way." |
| The sound, or the video, is kept | "The sound of the video is saved." or "The whole video is saved." |
| Speakers were asked for and no sound is kept | "The sound of the video is on its way, and then it will show who is speaking." |
| The speakers are labelled, and no voice has a name | "The recording now shows three voices without names. Say who they are, and the names are added." |
| The speakers are labelled, and some voices have names | "The recording now shows three voices, and one of them has a name." |
| Only one voice was heard | "Only one voice was heard in this video." |
| One part came and one did not | "The video is saved with its words, but the sound did not fit on the disk." |

The numbers of voices and names come from the recording's page. What a state of a recording adds:

- `present` carries the path for `read_media`, the height and the duration.
- `pending` carries the phase and, in a download, the bytes that arrived and the size that the site states. The media worker can also be the one at work.
- `unavailable` is for a live video, with the step to ask again after it has ended, and for a kept sound that holds no speech.

`sound` is `present` through a kept video that holds sound. When both are kept, `sound` gives the smaller file. `video` gives the kept video with the greatest height, and lists the others.

Each failure of a recording names its cause and its next step:

| Cause | The part says | Next step |
|---|---|---|
| Too little free disk | the free space, the floor and the size needed | free space, ask for a smaller height, or ask for the sound alone |
| Larger than the limit | the stated size and the limit | ask for a smaller height, or for the sound alone |
| HTTP 429, a 5xx status, or no network | that the site did not answer now | ask again later |
| Any other answer of the extractor, also when it gives only protected formats | the neutral reason of `ingest-media-links` | ask again later; diagnostics hold the extractor's message |
| Too slow, or the time limit | how far the download came | ask again within a day to continue from there |
| No container holds the streams | that they cannot be kept without re-encoding | none by this call |
| The file does not match the stated duration | that the download was not whole | ask again |
| The packages are missing or do not match | the extra to install or upgrade | install, then ask again |
| Speaker labels are not set up | the missing setup | set it up, then ask again |
| Removal is not offered here | that this install keeps no recording until it can remove one | none on this install |
| Three jobs are already open | that three recordings are waiting | ask again when one ends |

The service cannot tell a private video, a sign-in wall and a block apart, so it gives one neutral reason for all of them.

**A recording's page.** It takes the title, the domain, the projects and the protection of the video's Source, and the row's source kind. It states the canonical address, the date of the download, and the resolver with its version. It states the height, the codecs, the choice of the sound track (D5), and whether the service joined two streams. It says that the file is the site's own encoding, not the uploader's master.

**The spoken words are kept once.** A page holds the spoken words when it has the transcript of a recording, or captions that its header calls the language of the video. A translation does not, and captions of an unknown language do not. When another page of the video holds the spoken words, the worker publishes no text and starts no speech recognition, and the recording's page says where the words are. This holds also when the server labels every recording by default. When no page holds them, the first recording is transcribed as an upload is.

**What the agent is told.** The skill and the tool text add four things:

- Ask for the least that answers the question: the words, then the sound, then the video.
- Ask for `speakers` when the question is who said something.
- Pass the path of a `present` part to `read_media`. For a stretch, ask for the sound or the video, and then read the stretch there.
- Cite the recording for what is seen or heard, and the captions for the words.

### D9. The packages and their licences

| Package | Use | Licence, as its publisher states it |
|---|---|---|
| `yt-dlp` (already in `link`) | the resolver | Unlicense |
| `yt-dlp-ejs` | the solver scripts | Unlicense, with bundled parts under MIT and ISC |
| `deno` | the script runtime, as a program inside a Python package | MIT |
| `av` (already in `link`) | the join | BSD-3-Clause for PyAV itself; see below |

This change adds none of these: the `yt-dlp[default]` extra, which pulls a GPL library; an ffmpeg program; a proof-of-origin token provider; any yt-dlp plug-in.

**Old debt, not changed here.** The `av` wheel that the lock file names bundles libx264 and libx265, which are under the GPL. The `link` extra and the frame reader already install it. So this change claims nothing about the licences of the whole installed set.

The new extra `recording` holds `yt-dlp-ejs` and `deno`. The lock file pins `yt-dlp-ejs` to the version that the locked yt-dlp names. An upgrade of one without the other can stop every recording. So the service applies yt-dlp's own rule before a recording step and reports scripts that do not match (D3).

The managed `standard` profile and the personal server images take the extra, so the person installs nothing by hand. Hosted and Cloud images do not take it.

### D10. The sound and the video

**A recording is never replaced.** One rule covers every order of requests: a request that a kept recording answers downloads nothing, and any other files one more beside it.

| Kept | Asked | What happens |
|---|---|---|
| nothing | the sound | The site's sound stream becomes the recording. |
| the sound | the whole video | The video is fetched with its sound and filed beside the sound. |
| the whole video | the sound | Nothing. The video answers. |
| a video at 720 | no height, 720 or less | Nothing. The kept video answers. |
| a video at 720 | 1080 | When the site gives more than 720, a second video is filed. Otherwise nothing, and the reply says so. |

The sound is then stored twice, but it is small beside the picture. Fetching the picture alone and joining it with the kept sound fails when that sound was evicted, removed or taken from another track. Replacing the sound would move its labels, names and citations. The part names the smaller recordings, and the person can remove one.

**A call names no stretch.** `read_media` already takes a range. Fetching only a stretch needs an ffmpeg program. Each stretch would also be a file of its own, in which a frame at 4:10 is no longer at 4:10.

### D11. Who is speaking

Closest existing option: `media.process` with `diarize` on a kept recording. It transcribes the sound, labels each voice and keeps the earlier text on a page of its own. Gap: it needs a recording, and it needs the agent to know that.

`speakers` closes that gap and adds no second speech path:

1. The service checks that diarization is set up. When it is not, the part reads `not_fetched` with the setup step, and nothing is fetched.
2. When a recording with sound is kept, it goes to the media worker with labels asked. This is the one that holds a transcript, or the first one when none does.
3. When none is kept, the recording job fetches the sound and files it with labels asked. One transcription runs, not two. When the same call asks for the video, the video takes that place.

**The texts afterwards.** The captions stay as they are. The recording's page holds the labelled words with their times, as the service heard them. The agent reads that page for who said what, and the captions for the site's own words.

Labels are not put on the captions. A caption line has no end, can hold two voices, and can be in another language than the sound.

**Names.** A voice without an enrolled profile stays `Speaker A` or `Speaker B`. Enrolment is an owner action outside the chat, so most voices arrive without a name. In a chat, the person says who a voice is, and the agent renames the label with `media.rename_speakers`. That names the voice in this recording only. The service never takes a name from the title, the description or the words. The sentence and the part give the number of voices and how many have a name.

**When it does not work.** When labels were asked for and did not come, the worker publishes the timed words without them, as it does today. `speakers` then reads `failed`, and the next step is to ask again. One voice is a result and reads `present`. Sound without speech reads `unavailable`.

**Why the sound is kept.** The job could listen to the sound, keep only the labelled text and delete the file. That needs a speech path outside the media worker, and a person could not check or name a voice later. So `speakers` waits for removal, as the recordings do.

### D12. Cloud

No Cloud fetch is in this change. The supplier rule of `choose-video-text-parts` holds for these parts too. For them, the document must also give:

- the exact size and duration before the transfer;
- the site's own encoding at or below an asked height, with the codecs and a digest;
- whether the sound track is the original, the default or unknown;
- whether the video is live.

Two things stay with that later change. A Cloud account needs removal before it keeps a recording. A cell cannot label speakers, so it needs the existing attachment of speech results.

## Risks

- **Terms.** YouTube's terms do not permit a download without permission. The owner of a personal server accepts that for their own use. This weighs more than a read of text, so a recording needs its own request, and an override turns the row off.
- **The site closes the door.** The site may ask for a token or a sign-in for more formats. The recording then reads `failed` with the neutral reason, and the text and the comments still work. Task 1.1 checks today's state before the build.
- **Memory limit.** A script engine reserves a large address range. The child's address-space limit may stop it. Task 1.1 measures the recording steps and sets their limit.
- **Replica cost.** A recording reaches the owner's replica as any original does. Each one then takes paid space there.
- **Upkeep.** The solver scripts, the runtime and yt-dlp move together. A site change can stop recordings until the next Evermatter release.
