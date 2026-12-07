---
name: evermatter-media
description: 'Find, view, cite and keep media in Evermatter: PDFs, images, audio and video, with their transcripts, pages and frames. Use when the user asks about a recording, photo, scan or video, wants to look inside one, shares media to keep, or asks to correct a transcript or a misheard name or word in a recording.'
metadata:
  skill_contract: 332b6df7960e232a5e625f52470778d3c1d193e60a7951731aaaef93b5334cdc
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
The user asks about, views or shares a PDF, image, audio recording or video.

## Workflow
1. Check the `skills` that `recall_context` returned for an owner skill that covers this task. If one does, read it with `read_page` and follow its method through the steps below: it decides what to look for and where it goes.
2. Find media with `search_memory(query=..., file_types=["image", "video"])` or the artifact's terms.
3. Look inside: `inspect_memory(operation="media.image", arguments={...})` for an image, `media.video` for frames of a video, `media.preview` for a page or excerpt, and `read_page` for the extracted text, OCR or transcript. Check processing with `media.status`; `manage_memory(operation="media.retry", ...)` or `media.reprocess` fixes a failed or faulty run.
4. Get the original bytes with `download_files` when the user needs the file itself.
5. Keep new media before you analyse it: `save_source(files=...)`, or `save_evidence(files=...)` for proof; `upload_files` when you hold no file handle.
6. Cite the artifact with its timestamps, pages or frames. Write a note only for a durable finding, with the artifact in `sources`.
7. For a set of recordings and documents to compile, follow the multi-source steps of the source compilation pass in [writing](references/writing.md).

## Declaring the language
Evermatter detects each window's language by default, so a recording in several languages needs no declaration and a recording in one language reads in it. Do not ask the user which languages a recording holds; read `asr_languages` after processing. Give `language` only when the user names the one language of a recording: `manage_memory(operation="media.process", arguments={"path": ..., "language": <code>})`. `"multilingual": false` forces one detected language for the whole recording.

## Separate microphones
When each audio stream or channel of a recording holds one microphone, as in many interviews and podcasts, declare them once: `manage_memory(operation="media.process", arguments={"path": ..., "tracks": [{"name": "Host", "stream": 0}, {"name": "Guest", "stream": 1}]})`. Give `"channel"` for one channel of a stream, and `"single_voice": true` for a microphone that one person uses. Each transcript line then names its track. A transcribed recording takes the declaration with `media.reprocess`, which keeps the old transcript on a prior page. Reprocess with `"tracks": []` to read the recording as one mix again and clear the declaration. A file handle for `save_source` or `save_evidence` takes the same `tracks`. A repeat on `media.process` writes nothing.

## Faulty transcripts
Read the sidecar's `asr_languages` (each detected language's share of the speech), `asr_language_spans` (where each language was heard) and `asr_flags` (passages to doubt: a repeated line, an uncertain language, a window that mixes two) before trusting a transcript. `asr_language_spans_truncated` and `asr_flags_truncated` say a list was cut. A transcript in the wrong language, or one that repeats a line, is a processing fault, not content: fix it with `manage_memory(operation="media.reprocess", arguments={"path": ..., "language": <code>})` when the user names the one language, or without `language` to detect each window. The old extraction stays on a linked prior page.

A transcript made under the one-language rule, which detects one language for the whole recording, may hold silent translation. `inspect_memory(operation="maintenance.audit", arguments={"categories": ["single_language_transcript"]})` lists these transcripts; the default audit leaves the family out, so name it. Fix one with `manage_memory(operation="media.reprocess", arguments={"path": ..., "check_languages": true})`. The check detects each window's language, keeps the transcript and records the check when no other language holds enough speech, and otherwise decodes each window in its own language. Notes compiled from a replaced transcript show up as outdated on the Source's `unprocessed_source` finding: revise each in place with a governed edit, and never write a new note for it.
## Misheard names
Evermatter gives the speech engine names it already knows, so the user never lists them: the terms of each vocabulary — one whose `match` fits the recording, or one that applies to every recording — and, when the channel prior is switched on, the names that notes compiled from earlier recordings of the same family tag or project link to. A vocabulary is how a name reaches later recordings. Read the sidecar's `asr_hints` for the terms a decode used and where each came from. `asr_hints_withheld` counts names left out because their page, vocabulary row or linking note has other readers than the recording.

When the user corrects a misheard name, or you find one while compiling:
1. Write the right name in the note and link its Entity page, so the knowledge stays right.
2. Find a vocabulary with `inspect_memory(operation="records.inspect")`, which shows each collection's `speech_hints` declaration and its `match`. Add the name as a row: `add_record(collection=<title>, item={<term field>: <name>}, why=...)`.
3. With no fitting vocabulary, create one with its first row: `add_record(collection=<title>, item={"term": <name>}, new_collection={"natural_key": ["term"], "speech_hints": {"term": "term", "match": {"tags": [<family tag>]}}}, why=...)`. Give `match` when the names belong to one family of recordings, and leave it out for names that fit every recording. Add many names at once with `manage_memory(operation="records.bulk_upsert", ...)`.
4. For one recording only, give its own terms: `manage_memory(operation="media.reprocess", arguments={"path": ..., "hints": [<name>, ...]})`. A file handle for `save_source` or `save_evidence` takes the same `hints`. Reprocess with `"hints": []` to clear them.
5. Find other transcripts that hold the misheard form with `search_memory(query=<misheard form>, options={"mode": "keyword"})`, and reprocess each with `media.reprocess`. Revise each note compiled from a replaced transcript in place.

When a reply says that hint terms are off on the configured speech engine, tell the user: the vocabulary keeps the name, and the engine decodes without it. When a reply says one hint layer is off — the speech engine does not use a recording's own terms, the channel prior, or one kind of vocabulary (one a `match` scopes to some recordings, or one that applies to every recording) yet — tell the user the name is kept and which route still works, for example a recording's own `hints` or the other kind of vocabulary.

## Speech results from the owner's machine
An owner's agent that transcribed or diarised a recording on its own machine attaches the result with `manage_memory(operation="media.attach_speech", arguments={"path": ..., "binary_sha256": ..., "binary_size": ..., "segments": [...], "turns": [...], "engine": ...})`. The call binds to the original by SHA-256 and size, fills a pending or failed Source, and replaces an unlabelled result while it keeps the old one on a linked prior page. A labelled or named result is replaced only with `"replace_labelled": true`, which the person asks for. A repeat writes nothing. Rename the labels afterwards with `manage_memory(operation="media.rename_speakers", arguments={"path": ..., "renames": {"Speaker A": ...}})`; it enrols no voice, which is the owner's `enroll-speaker` action. Process a page whose turns are merged, with no timestamps, again with speaker labels before an attach, because names carry only by timed lines.

## Output contract
What the media shows or says, cited by timestamp, page or frame, and what was kept or written.

## Save rules
Media stays in Sources or Evidence. Notes cite it instead of pasting whole transcripts.

## Mistakes to avoid
Do not claim visual or audio content from a file name. Do not discard media after extracting text. Read an extracted text in full before concluding from it.
