---
name: evermatter-media
description: 'Find, view, cite and keep media in Evermatter: PDFs, images, audio and video, with their transcripts, pages and frames. Use when the user asks about a recording, photo, scan or video, wants to look inside one, or shares media to keep. Also when they ask, with no link, what a video, a channel or a public video maker said, also by nickname, or what people online say about a product, place or public topic that their own memory does not answer.'
metadata:
  skill_contract: 0.268.0
  version: "0.2.0"
---

# evermatter-media

This workflow builds on the `evermatter` skill. Its rules apply here and are not
repeated. If that skill is not loaded, load it; a client that cannot load it calls
`read_instructions(profile="compact")` for the portable rules. Before the first
compiled-note write of the session, read [the authoring contract](references/semantic-authoring.md);
the same file sits in the `evermatter` skill's folder, and `read_instructions(section="authoring")` serves it too.
Each call's fields are in the tool's description and in `read_instructions(topic=<tool or operation>)`.

## Purpose
Work from what media actually shows or says, and cite it precisely.

## When to use
The user asks about, views or shares a PDF, image, audio recording or video, or asks what public videos say about a subject.

## Workflow
1. Check the `skills` that `recall_context` returned for an owner skill that covers this task. If one does, read it with `read_page` and follow its method through the steps below: it decides what to look for and where it goes.
2. Find media with `search_memory(query=..., file_types=["image", "video"])` or the artifact's terms. When the user gives a reference instead of a file, such as a title, a screenshot or an earlier mention, search Evermatter first with `search_memory`: an earlier private upload has no link. Only when the item is not there, resolve it to its link with your own search and vision. A second save of one link keeps one Source.
3. Read the extracted text, OCR or transcript with `read_page`. This plugin has no tool that shows a picture or a frame of a video, or measures audio: give the person the original with `download_files`. Check processing with `check_progress(of="recording", id="<recording>")`; `transcribe_recording` with `run="retry"` or `run="again"` fixes a failed or faulty run.
4. Get the original bytes with `download_files` when the user needs the file itself. On a personal server, a page you make for the user alone can play a recording from that link in an audio or video element, until the link ends: whoever holds the page can fetch the file until then. To let the person hear a passage, pass on the audio read's excerpt link instead.
5. Keep new media before you analyse it: `save_source(files=...)`, or `save_evidence(files=...)` for proof; `upload={path}` of the same two tools for a file on a computer where you run shell commands. A file attached to the chat goes in `files` first.
6. Cite the artifact with its timestamps, pages or frames. Write a note only for a durable finding, with the artifact in `sources`.
7. For a set of recordings and documents to compile, follow the multi-source steps of the source compilation pass in [writing](references/writing.md).

## When an operation seems missing
If `read_instructions` says this client's tool list is older than this release, tell the person to refresh this connector, and do not say that the feature does not exist. If it says the list is not tracked, say only that you cannot find the operation here.

## The excerpt link
An audio read's `excerpt` holds a link that downloads the range it read as a lossless file, which the person can play. Pass the link to the person as it is; never fetch it, inline it or paste its bytes. It expires, so read again for a fresh one. When `excerpt` says the link is unavailable, give its `reason` and keep the measurement.

## When an original is restoring
An original that was moved to storage answers `MEDIA_RESTORING` while it comes back. The reply gives `estimated_seconds` and the `estimate_basis` it was judged from, or `unknown` before any restore has been timed. A restore that waits for a free slot also gives `waited_seconds`, and its estimate counts the bytes ahead of it; another waiting restore may take the slot first, so the time can grow. Retry the same read after that time; the restore keeps running between calls. Never download or upload the file again to get around it.

## Declaring the language
When a recording's languages are unknown at ingest, ask the user once which languages it holds. Declare one on the first processing with `transcribe_recording(recording=..., run="first", languages=["<code>"])`. When the user names two or more languages that each speak for long stretches, such as a lecture with a talk in another language, declare them as `languages=["<code>", "<code>"]`: each long stretch is then read in its own language, and a short phrase keeps the language around it. A set is slower, and only the faster-whisper engine reads one; another engine refuses the call and says so. Leave `languages` out when the user cannot name them.

When each audio stream or channel of a recording holds one microphone, as in many interviews and podcasts, declare them when you save it: a file handle for `save_source` or `save_evidence` takes `tracks`, such as `[{"name": "Host", "stream": 0}, {"name": "Guest", "stream": 1}]`. Give `"channel"` for one channel of a stream, and `"single_voice": true` for a microphone that one person uses. Each transcript line then names its track. This plugin cannot declare them later on a kept recording.

## Faulty transcripts
Check the sidecar's `asr_language`, `asr_language_probability`, `asr_language_source`, `asr_language_mode` and `asr_speech_seconds` before trusting a transcript; under a declared set, `asr_languages` gives the seconds read in each language. A transcript in the wrong language, or one that repeats a line, is a processing fault, not content: fix it with `transcribe_recording(recording=..., run="again", languages=["<code>"])`, or with two codes when a long stretch in a second language came out in the first. The old extraction stays on a linked prior page.

## Names a transcript misspells
A read or search that returns a recording's transcript can carry `speech_terms`: the names and terms the vault lists for its recordings. When a word in the transcript sounds like one of them and the context supports it, write the listed spelling. Keep every other word as the transcript has it, and leave the stored transcript as it is. A field with `unchecked` means the list could not be read: say that names were not checked against it. `left_out` counts terms that did not fit. This plugin does not add a name to that list: when the person gives the spelling of a name their recordings get wrong, say that another connected app can add it.

## Speakers and voices
A diarised line names its speaker: a known voice by its profile's name, an unknown one as `[Speaker A]`. A line that runs across another speaker's interjection is usually split at the turn, and each part takes its own speaker; one whose parts would lose a word stays whole; the sidecar counts `asr_lines_split` and `asr_lines_left_whole`. For what one person said, search with a query and `options={"speakers": ["<name>"]}`: each hit's passage holds only that person's lines, each with its start and end, or `unknown` where the transcript has no times.

## Discussing a recording
Keep four kinds of statement apart: what the presenter claims, what viewers say in comments, facts you checked against an independent Source, and your own interpretation. Attribute each claim to the Source it came from, follow the rule "Distinguish attributed accounts from established facts" in [semantic authoring](references/semantic-authoring.md), and give a checked claim its unit `verdict`. When the user asks or the capture disposition allows, record the discussion's conclusions with `save_episode`, so a later session can answer from them.

When you report what viewers say, say where they agree with the video, where they dispute it and what they add, each apart from what the video claims. Say how many comments you read, and how many the site states when `parts` gives it.

## What you could not reach
Name every part of the media you could not reach: the recording itself, its frames, its audio or a pending transcript. Never silently fill a gap with general knowledge about the work. When you add background the user asked for, say that it comes from general knowledge, not from the media. A transcript is what was said, not access to the recording: do not describe its sound or picture from the transcript.

## Output contract
What the media shows or says, cited by timestamp, page or frame, and what was kept or written.

## Save rules
Media stays in Sources or Evidence. Notes cite it instead of pasting whole transcripts. A saved web page names its pictures at the end of its text and does not keep them: when an answer rests on a chart or diagram, save that picture by its address, as "Save a page, document or audio file by its address" in [tools](references/tools.md) says. Never say that a page has no pictures because its text names none.

## Recordings of other people
Evermatter starts no recording. It transcribes the audio that a person saves, and it names speakers only from voices that the owner enrolls. When the user saves a recording of other people, or enrolls another person's voice, tell them to tell those people first.

## Memory connectors
Each result's `store` block names the Evermatter that answered. When the user names a different Evermatter, use the connector they named; if it is unavailable, say so plainly and write nothing elsewhere. When you confirm a save, name the vault shown in `user_summary`.
If the user names no destination, try the default connector first, even if it is read-only. Only a `VAULT_READ_ONLY` refusal with `error.primary` can redirect the save.
Check `read_instructions` on candidate connectors. Send the refused call once, only where `store.vault_id` matches `error.primary.vault_id` and `store.read_only` is absent or false. Never guess by name. If none matches, tell the user and write nothing elsewhere.
Report every other failed write, a failure at the primary included. Never send its content through another memory connector.
Without a choice or default, check each connector's `store`; a connector you only read from is not a default. If writable connectors show different `store.vault_id` values, ask which to use before writing.

## Mistakes to avoid
Do not claim visual or audio content from a file name, or describe how audio sounds from its measurement. Do not discard media after extracting text. Read an extracted text in full before concluding from it.
