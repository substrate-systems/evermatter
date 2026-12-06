# Tasks

## 1. Comparison

- [x] 1.1 Score two samples against one transcript, with the word minimum, the share and the offset check. Verify on real speech in several languages, one without spaces between words: the right recording matches; the same intro with another episode, a same-length other recording, the same text read at another pace against timed subtitles, and a translation do not. Set the constants on one half of the cases and confirm them on the other half. Evidence: a private run record, noted in the PR.
- [x] 1.2 Find candidates by quoted triples. Verify that the right transcript ranks first beside an excerpt of the same talk, a recording page with the same words and ten unrelated transcripts.
- [x] 1.3 Decode two bounded windows from a held original and transcribe them with the active engine. Verify with an audio file, a video and an unreadable file, and on real speech with the personal engine and the Cloud engine's model, run locally. Evidence: a private run record, noted in the PR.
- [x] 1.4 Verify that the right page is among the eight in a generated vault of the store target that the Scale section names, with many long transcripts, and keep the run file. Evidence: a private run record, noted in the PR.

## 2. Link and text

- [x] 2.1 Add `transcript_of` and the pointer field `transcripts`. Verify that the relation reads from both pages, that an agent can remove one of two links, that neither step adds to a page that has the field, and that the page tells an automatic match from a person's link.
- [x] 2.2 Compare before speech recognition, and carry the text, the link and the transcript's hash through the extraction result. Verify in file mode and store mode: timed subtitles are used; a cue gap, an offset, a speaker request on the job or the page, or a transcript that changed before the commit gives speech recognition; a vault without unlinked subtitles takes no sample; a resumed recording is not sampled again.
- [x] 2.3 Hold speech claims while subtitles are being read. Verify both files in one filing call, in both orders, and that a blocked subtitles job, a failed one and a result that never publishes do not stop speech.
- [x] 2.4 Add the ledger stage after published text. Verify the transcript arriving later, a document as a transcript, attached and adopted text, two recordings of one talk, a worker that stops during the stage, and that neither a link write nor a request to transcribe again queues it.
- [x] 2.5 Queue the transcribe-again job when the link that supplied the text is removed, by a tool and in the file. Verify that the old text stays until the new text is published, that the new text clears `text_from` and nothing is queued again, that a failing recording is tried once, that unlinking and then deleting the transcript still works, and that removing another link, or moving or deleting the transcript, queues nothing.
- [x] 2.6 Apply the disclosure rule at the comparison and at the commit, and remove `transcripts`, `transcripts_matched` and `text_from` for a reader who may not see the target. Verify a transcript in a folder with another policy, a raw-protected transcript, a scope added between the two checks, and a transcript restricted after the link.

## 3. Outcome

- [ ] 3.1 On the installed release, file a transcript and its recording in both orders, on real files. Verify the link, the text used, a restart, and that removing the link alone gives the recording its own transcription.
- [ ] 3.2 Add the user note, then synchronise the spec and archive this change.
