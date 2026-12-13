# Design for matching transcripts to recordings

## Context

Subtitle files are Sources with the media type `subtitles`, and their readable cues are timed lines. The speech worker publishes the same kind of timed lines on a recording's page. The worker's child records a result in the media ledger, and the parent validates and commits it.

## Goals

- A person drops in both files, in either order, and gets one linked pair with no further step.
- A wrong link is rare, visible and easy to undo. Supplied text never hides speech that nobody transcribed.
- The comparison uses no model beyond the speech engine that would run anyway, and works the same on a personal install and in Cloud.

Out of scope: translations, joining excerpts, and speaker identity.

## Decisions

### D1. Two samples decide

A sample is 30 seconds of speech. The worker takes one at one third and one at two thirds of the recording, past an intro that other episodes share. PyAV seeks to the place, decodes only that window, and gives it to the engine that would transcribe the recording.

Each sample becomes word triples through the query tokeniser of full-text search. Times and speaker labels are removed first on both sides. A sample fits a transcript when at least a set share of its triples occurs in one stretch of that transcript. A sample with too few words fits nothing.

A recording and a transcript match when both samples fit the same transcript in the same order. For a timed transcript, the two stretches must also start at the same offset from the samples. The share, the word minimum and the offset tolerance are constants of the method, set on one half of the recordings in the tasks' check and confirmed on the other half. One sample alone can reach the share by chance, most of all in a script without spaces, so no rule here accepts one sample.

This compares wording, so a translation does not match. A read text that is recorded twice can link to one transcript: always when the transcript has no times, and when it has times only if both readers keep almost the same pace. Both recordings then truly hold those words. Subtitles converted between frame rates drift and do not match. A missed match costs only the transcription that would have happened anyway.

### D2. Full-text search proposes the candidates

The samples' triples are the query, as quoted phrases. Single words find the right page much less often among long transcripts. The index returns at most eight pages, and only these are read and scored.

Before speech recognition, the candidates are `subtitles` pages that no recording links to, because only those can supply text. A vault without such a page takes no sample. After text is published, the candidates depend on which side was published:

- For a recording's text, they are all other Sources with text, including `subtitles` pages, documents and pasted notes. Audio and video pages, prior extractions and part pages are excluded, so two recordings of one talk do not become each other's transcripts.
- For any other Source's text, they are the audio and video pages with text.

No registry entry or code names a kind of transcript.

### D3. Where the comparison runs

1. **Before a recording is transcribed.** The worker has claimed an automatic speech job, and neither finished text nor speech progress exists. It compares, then either records the transcript's text as the result or transcribes in the same claim. A match that cannot supply text adds nothing here, because step 2 adds its link. A build or setting without phrase search takes no sample, because no search can find a transcript. No job waits for a person, so no hold or deadline exists.
2. **After text is published.** One comparison stage in the media ledger follows. While the index cannot answer, the ledger returns the stage and tries it again later; a build or setting without phrase search queues no stage, because its search never answers. The ledger queues it in the transaction that ends a published extraction result. The two publishers that bypass that transaction, attached speech and adopted text, queue it after their page commit; a crash between the two loses only that comparison. It compares stretches of the published text and can only add a link. Text that `subtitles` supplied to a recording, and a write that only adds a link, queue nothing. A pasted note has no extraction, so it queues nothing and links only to a recording that is transcribed after it.

The worker does not claim speech while a `subtitles` job is claimable or running, or while a `subtitles` result younger than five minutes waits to be published. It passes the existing filter for media types to the claim, and other work continues. The supervisor starts no worker for that speech alone. A blocked, failed or older row does not count, so subtitles cannot stop speech for good. One filing call queues its subtitles before its recordings. When the files arrive in separate uploads and speech recognition has already started, the recording keeps its own text and step 2 adds the link.

A recording shorter than four minutes skips step 1, because the samples would cost a large share of its transcription. Step 2 still links it. A request to transcribe again skips both steps. A first plain request to process is the same as the automatic job, because nothing is transcribed again.

### D4. The link is a page relation

The core relation `transcript_of` points from the transcript to the recording. The recording's page holds it in the field `transcripts`, which the relation registry projects in reverse, as it does for `superseded_by`. The page-field registry marks the field as a pointer, so a person's agent can edit it on a Source page. The transcript's page does not change.

In step 1, the link travels in the extraction result with the supplied text and the transcript's content hash. The parent checks the transcript again and commits the text and the link in one write. When that check fails, the parent returns the job, and the recording is transcribed or compared again.

One comparison adds all its matches together, and neither step adds to a page that already has the field. So a person removes a link by editing the list, also when that leaves it empty, and the link does not return. Deleting the whole field lets a later comparison link the recording again. When `text_from` is set, deleting the field also starts the undo below, whose transcription queues no comparison, so only text published later on another page can link the recording again.

A match that nobody confirmed must be visible and have one undo.

**Visible.** Three more fields on the recording's page show it:

- `transcripts_matched` lists the links that the comparison added, and `transcripts_matched_at` holds its time. One time is exact, because a page receives links from at most one comparison. A link that a person added is only in `transcripts`.
- `text_from` links to the transcript that supplied the text. It describes the published text, as the engine's name does, so every later publication of other text clears it.

Both link fields are pointers like `transcripts`, so a move rewrites all three together.

**One undo.** Removing the link to the transcript in `text_from` queues the existing job that transcribes a recording again. That job keeps the old text until the new text is published, and D3 already makes it skip both steps. The edit that removes the link queues the job when it commits. For an edit made in the file itself, media reconciliation makes the check at its next periodic sweep, once the recording has no job of any kind. That can be hours later, and the page shows nothing until the new text is published. Reverting the edit brings the link back, but it does not withdraw a transcription already queued, which then clears `text_from`.

The undo applies when `transcripts` holds no entry for the target of `text_from`. Two links are the same when they name the same vault path, with or without the knowledge-base folder, the `.md` suffix, an alias or a heading. A bare name compares as written, so rewriting the link as a bare name starts the undo. So a moved or deleted transcript never starts the undo, because both fields still agree, and unlinking a transcript before deleting it does. The undo queues nothing while the recording has an extraction job in any state, so a recording that fails is not tried again and again.

### D5. When the transcript's text is used

The recording takes the text only when all of these hold:

- The transcript is timed, and the offset is at most a few seconds.
- Its first cue and its last cue start near the two ends of the recording.
- No two cues in a row start further apart than a set bound. A longer gap may hide speech, which only speech recognition can rule out. The bound counts from start to start, because a page's timed lines hold no end times.
- Nothing asks for speaker labels or separate microphones for this recording, by its job, its page or the deployment.

In every other case the recording gets the link and is transcribed. D4 says how the page shows this. The conditions are strict on purpose, so many true pairs are linked and still transcribed.

Reading the transcript as a reference on each access was the alternative. Every reader of recording text would then need a second disclosure check, so this design copies the text once.

### D6. Disclosure

The worker uses or links a transcript only when both pages have the same set of governance scopes, the same access tier and the same raw-protection mark, and the transcript is not inside a signed document container. A signed container's own rules also decide who reads a document inside it, and a recording is never inside one. The parent checks this again at commit. Equality is exact, while "every reader of one may read the other" cannot be computed from the policy's selectors and exclusions. When one differs, the recording is transcribed and no link is added.

The link fields `transcripts`, `transcripts_matched` and `text_from` join the reference fields that disclosure removes for a reader who may not see the target. So a transcript that is restricted later is no longer named. Text that the recording already holds stays, as with any text that was copied between pages.

### D7. Failure

In step 1, a failed sample or search ends the comparison, and the recording is transcribed. In step 2, an index that cannot answer returns the job to the queue, and a stage queued before phrase search was switched off ends with no link. A page that cannot be read is not compared. An original that cannot be decoded, an engine that fails on a sample, a page that moved or cannot be read, and an index that cannot answer are logged as warnings; any other failure is a defect, logged as an error. The signals that the engine is busy or out of memory are not failures of the comparison: they return the job, as they do during transcription. Each comparison has one time budget: step 1 that runs past it transcribes the recording, and step 2 adds the links it has found. A comparison reads at most a set number of characters of a page, more than a day of speech in timed lines, and does not compare a longer page.

## Scale

The store target is 20,000 pages, and the Cloud target is 10,000 tenants. One comparison reads two 30-second windows, runs one bounded search for each and scores at most eight pages. It runs in the background media worker, never in a request. Step 1 costs speech recognition of its two 30-second windows, only for a recording long enough to hold both apart, and only in a vault with subtitles that belong to no recording yet. Step 2 decodes nothing: it runs two bounded searches and scores at most eight pages, each read up to the cap of D7. It runs only for text long enough for two samples, and for text that is not a recording's only in a vault with a recording page, which an indexed lookup for each speech type decides. Existing stores take that index at their next owner-schema pass; until then the lookup reads the catalogue rows, which hold no page text.

## Risks

- **A wrong transcript replaces speech recognition.** Both samples, their order, one offset, both ends and the gap bound must agree. The page shows where its text came from, the recording's bytes never change, and removing the link transcribes the recording.
- **Two transcripts fit one recording**, such as two versions of the same subtitles. Both are linked, and the one with more cue text gives the text.
- **The samples fall in music or silence.** Then nothing matches, the recording is transcribed, and step 2 of D3 can still link it.
- **An excerpt holds neither sample.** It does not link. A person can add the link.
