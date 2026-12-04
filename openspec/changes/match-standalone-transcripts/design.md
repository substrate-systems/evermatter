# Design for standalone transcripts and recording matches

## Context

The attachment path already keeps exact originals. The speech attachment path already publishes an extraction under the recording's write guard. Reviews can show evidence from the upkeep store, and the media worker already checks for a completed transcript before ASR and again before publication.

## Goals

- Keep exact transcript input, one searchable Source and clear extraction state.
- Use a confirmed match to avoid duplicate automatic transcription when possible.
- Deliver matching, decision and retry through the existing review and media surfaces.

## Decisions

### Intake and extraction

Read timed text with a maintained parser that supports both formats. [webvtt-py](https://github.com/glut23/webvtt-py/releases/tag/0.8.0) is the candidate because it reads SubRip and WebVTT from a buffer. The optional publisher-caption reader covers WebVTT in the link extra. `pysubs2` also reads both and adapts WebVTT through SubRip. Verify cue text, order, fractional times and malformed input before pinning the dependency.

Use the import and attachment paths to keep the original and publish text. Reuse the text decoder for plain text and the speech renderer for timed lines. The caller declares the media transcript kind for plain text. Put that kind and its capability in the registry so ordinary session transcripts retain their existing meaning. Cap input before a whole-file parser runs. Preserve an unreadable original with its extraction status.

Check additional media extensions against the existing sound, video and image decoders before registering them. The file registry remains the point of dispatch for both attachment and filesystem intake.

### Match evidence and work ordering

Use source or media intake events to enqueue a bounded match check when either side arrives. Query up to eight released counterparts through indexed capture and intake dates. Cue bounds narrow the timed search. A bounded recent-intake lookup also lets plain text and absent capture dates reach comparison. Filing time orders this lookup and supplies no match evidence.

Use the existing PyAV audio iterator and ONNX Whisper worker for a sample. Acquire a held local original, use at most 32 MiB of decoder input, and retain at most 12 seconds of audio. The sampler declines an evicted original when the store cannot provide a bounded read. One recording revision shares one sample across its pairs. Give the sampler and comparison one attempt and at most one retry within the original time budget. Bound in-flight work through the existing worker queue. Record the input revisions, sample limits and method.

Add a versioned question in the instrument registry for speech agreement. Start with the repository-pinned multilingual mDeBERTa verifier in `claims.VERIFIER_PINS` and the existing frozen runtime. Its admission for speech agreement needs its own fixture proof before release. The question reports agreement, disagreement or abstention. Comparison of two excerpts does not establish whole-recording coverage. The deterministic upkeep family can expose a current reading as a proposal. Review reads validate stored evidence and exact versions. Apply disclosure before sampling, before instrument input and when serving the review item.

Before the worker can claim an automatic job for a recording, run the bounded structural lookup and store any hold in the same enqueue transaction. If a transcript arrives later, add a hold by compare-and-swap only while the matching automatic job is pending. Share the deadline predicate between the scheduler's peek, worker wake and claim. The first deadline covers sampling and review. Later proposals and restarts keep that deadline. Only a live proposal keeps the hold after the comparison finishes. Disagreement, abstention, a withdrawn proposal, rejection, capability failure and expiry each reopen the ordinary processing path at once. A held combined job can defer other automatic work for that recording during the same window.

Store whether the speech request is automatic or explicit, including explicit process, reprocess and speaker-label requests. Existing rows without a verified automatic origin keep their normal eligibility. Eligibility holds stay disabled until a deployment sets its maximum wait for a plausible match. The documented value is 24 hours. It gives a person a day to confirm before automatic speech runs. Its cost is that the speech of a held recording, and any work in the same combined job, can be up to 24 hours late. A confirmation after the deadline adds the relation and keeps the automatic transcript. The deployment owner decides whether and where the optional matching instrument runs on Cloud.

### Confirmation

Add a typed acceptance to the existing review decision. Its fingerprint binds the two admitted Sources, the original recording revision, and the transcript payload digest. Both must still pass disclosure and the recording must still admit the write.

Use the guarded speech attachment write to publish a recording-side binding. A reverse registry projection publishes `transcript_of` without changing the transcript Source. To supply an extraction, store a versioned reference to the transcript. Resolve its excerpts and parts through both Sources' current disclosure rules on every read. Search keeps the text in the transcript's own index and resolves the recording through the same two-source check. A restricted audience receives the same response as a reader for whom the reference is absent. A relation-only decision remains available when the two-source read path cannot serve supplied text. The sidecar batch binds the transcript read guard with the recording write guard.

A single confirmation can attest whole-recording, same-language coverage and request that the recording use the supplied text. A short sample and cue bounds support review of that decision. An excerpt, a translation or uncertain coverage gets a relation and keeps automatic speech eligible. Timed input must fit the current recording. For qualifying plain text, expose the source text with unknown timestamps. If the bound transcript revision disappears, the recording's state reports its supplied text as unavailable to callers who can see that decision and the ordinary processing path can recover.

Record the decision's replay identity in the same commit, then retire only pending automatic speech work that the supplied text satisfies. Resolve a review ID directly against the current candidate or its accepted receipt. Apply both-input disclosure before returning either. Page the transcript family from an index on its queue keys and bound the read to the requested window.

Use one bounded speech-satisfaction check across reconciliation, pre-ASR, publication and retirement. It accepts a live supplied reference only when the exact bound revision and its usable text still exist. A missing or changed reference restores eligibility for ordinary speech work. A transient lookup failure stays unknown. Reader disclosure governs presentation and leaves the job's satisfaction evidence independent of the requesting reader.

If automatic ASR already published, or the owner explicitly requested speech extraction, confirm the relation and keep that extraction choice. If a running automatic result arrives after a supplied transcript commits, the stale-result and speech-satisfaction checks preserve the supplied text.

## Proof and scale

Use the store target of 20,000 pages, 100,000 units and 120,000 edges and the Cloud target of 10,000 tenants. Bound the candidate query, sample acquisition and comparison per vault. Keep review listing and exact-item reads inside the existing interactive deadline. Those requests read one bounded page or one pair and open no model call or corpus scan.

Prove file and store custody, two arrival orders, the day-later match and unrelated speech claiming while a review waits. Test the first claim racing admission and an explicit request racing a decision. Race confirmation with a changed original, later disclosure changes, lost acknowledgement and automatic publication. Restart the installed worker with a live reference, a lost reference and an expired hold. Use a separate key owner for the model cases and run the approved real-model check. Include multilingual negative twins, a same-length unrelated recording, an excerpt from the right recording, hostile file content and provider failure. Keep the model case selection and spend in the evaluation record.

## Risks

The wrong match exposes unrelated text and can waste the original extraction opportunity. Confirmation checks the evidence and publishes one guarded decision. Missing or partial evidence leaves the files available and the ordinary processing route usable.
