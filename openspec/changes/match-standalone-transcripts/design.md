# Design for matching transcripts to recordings

## Context

Subtitle files are Sources with the media type `subtitles`, and their readable cues are timed lines. The speech worker publishes the same kind of timed lines on a recording's page. The speech attachment path can already publish supplied segments on a recording's page, with checks on the original, the page and the duration.

## Goals

- A person drops in both files, in either order, and gets one linked pair with no further step.
- A wrong link is practically impossible, visible and easy to undo.
- The comparison is cheap, uses no model beyond the speech engine that would run anyway, and works the same on a personal install and in Cloud.

Out of scope: translations, a transcript that covers only part of a recording beyond a link, and speaker identity.

## Decisions

### D1. Two samples decide, at a constant offset

A sample is 30 seconds of speech. The worker takes one at one third and one at two thirds of the recording. Both lie past an intro that other episodes share. PyAV seeks to the place, decodes only that window, and gives it to the engine that would transcribe the recording.

Each sample becomes word triples through the tokeniser that full-text search uses. A sample fits a transcript when at least a set share of its triples occurs in one stretch of that transcript. A sample with too few words fits nothing.

The recording and the transcript match only when both samples fit the same transcript in the same order. For a timed transcript, the times of both stretches must also differ from the samples' own times by the same offset. The threshold, the minimum word count and the offset tolerance are constants, set from the model check in the tasks. They are properties of the method and do not change by customer or vault.

This compares wording, so a translation or a different talk on the same subject does not match. A different recording of the same read text does not fit at one offset. A missed match costs only the transcription that would have happened anyway.

### D2. Full-text search proposes the candidates

The samples' words are the query. The existing index returns up to eight pages that are transcripts: media type `subtitles`, or a Source whose kind the source registry marks as a media transcript. The marker is a closed attribute on the registry entry, so code names no kind. Only these eight are read and scored, whatever the size of the vault.

A vault that holds no transcript skips the samples. Filing time and capture dates play no part, because recordings often have none when the worker starts.

### D3. The comparison runs where the work already is

1. **A recording is about to be transcribed.** The worker has claimed an automatic job, and no finished text exists. It compares, then either publishes the transcript's text or goes on to transcribe in the same claim. No job waits, so no hold, deadline or queue state exists.
2. **Text was just published** for a recording or for a transcript. The same comparison runs on the published text instead of samples: two stretches of the recording's text, searched among transcripts, or two stretches of the transcript, searched among recordings. It can only add a link.

A recording shorter than four minutes skips step 1, because the samples would cost a large share of the transcription. Step 2 still links it.

An explicit request to transcribe again skips both steps. So a person who removes a link and asks for a new transcription is not overruled.

### D4. The link is a page relation

The core relation `transcript_of` points from the transcript to the recording. The recording's page holds it in the field `transcripts`, which the relation registry projects in reverse, as it does for `superseded_by`. The transcript's page does not change. The media pipeline already owns and commits the recording's page, so the link and the text land in one guarded write.

Removing the entry from `transcripts` removes the link. A person can also add one by hand.

### D5. When the transcript's text is used

The recording takes the text only when the transcript is timed, the offset is at most a few seconds, and its cues reach both ends of the recording within a tolerance. The text then goes through the existing speech attachment write, so all readers of a recording's text work unchanged. The page names `subtitles` as what extracted it, and the link names the source.

A transcript without times, an excerpt or an offset gives a link only, and the recording is transcribed, so it has searchable times.

Reading the transcript back as a reference on each access was the alternative. It would need a second disclosure check in every reader of recording text, so this design copies the text once.

### D6. Disclosure

The worker uses a transcript for a recording only when the recording's page is at least as restricted: the same access tier and folder rules let in no reader that the transcript keeps out, and the recording holds every sensitivity class that the transcript holds. Otherwise it neither copies text nor adds a link, and the recording is transcribed.

A later restriction of the transcript does not reach a copy that the recording already holds, as with any text that a person copied between pages. The link itself follows the existing relation rules: a reader who may not see one end sees no link.

### D7. Failure

Any failure of a sample, a search or a read ends the comparison, and the recording is transcribed. The comparison has one time budget and no retry. The worker records why a recording was not matched in its log, without page text.

## Scale

The store target is 20,000 pages, and the Cloud target is 10,000 tenants. One comparison reads two 30-second windows, runs one bounded search per window and scores at most eight pages. It runs in the background media worker, never in a request. Its cost is about one minute of speech recognition for a recording of at least four minutes, and only in a vault that holds transcripts.

## Risks

- **A wrong transcript replaces real speech recognition.** Both samples, their order and one offset must agree. The page shows where its text came from, the recording's bytes never change, and an explicit request transcribes it.
- **Two transcripts fit one recording**, such as two versions of the same subtitles. Both are linked, and the one that covers most of the recording gives the text.
- **The samples fall in music or silence.** Then nothing matches, the recording is transcribed, and step 2 of D3 can still link it.
