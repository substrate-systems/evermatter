# Tasks

## 1. Comparison

- [ ] 1.1 Score two samples against one transcript, with the word minimum, the share and the offset check. Verify on real speech: the right recording matches; the same intro with another episode, a same-length other recording, the same text read again, a translation and a short excerpt do not. Set the constants on one half of the cases and confirm them on the other half.
- [ ] 1.2 Decode two bounded windows from a held original and transcribe them with the active engine. Verify with an audio file, a video and an unreadable file on each supported engine.

## 2. Link and text

- [ ] 2.1 Add `transcript_of`, the `transcripts` field and the registry attribute for media transcripts. Verify that the relation reads from both pages and disappears when the field entry is removed.
- [ ] 2.2 Compare in the worker before speech recognition, and publish the text and the link in one write. Verify in file mode and store mode: a timed transcript is used; an untimed one, an excerpt and an offset give a link and speech recognition; a vault without transcripts takes no sample.
- [ ] 2.3 Compare after text is published for either side. Verify the transcript arriving after the recording, and that an explicit request to transcribe again adds no link.
- [ ] 2.4 Apply the disclosure rule. Verify that a transcript in a more restricted folder, or with a class that the recording lacks, is neither copied nor linked.

## 3. Outcome

- [ ] 3.1 On the installed release, file a transcript and its recording in both orders, on real files. Verify the link, the text used, a restart, the removed link and the repeated transcription.
- [ ] 3.2 Add the user note, then synchronise the spec and archive this change.
