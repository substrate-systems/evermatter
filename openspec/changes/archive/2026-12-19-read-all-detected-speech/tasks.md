## 1. Read on where the model asks for it

- [x] 1.1 Read the rest of each batched window that the model left open, within the declared reads, and leave a closed window alone. Proof: `tests/test_batched_speech.py` on the installed engine with planted answers, and a run of the real model on public recordings.
- [x] 1.2 Mark a stretch that gives no sure text, and count the marks that the transcript holds. Proof: `tests/test_batched_speech.py`, the test of the count under declared tracks in `tests/test_speech_tracks.py`, and the sidecar test in `tests/test_media_reprocess.py`.
- [x] 1.3 Run `tests/test_batched_speech.py` on every pull request, on the locked engine. Proof: the link-capture job in `ci.yml`.

## 2. Delivery

- [x] 2.1 Name the mark and its count in the media skill. Proof: `scripts/refresh-skill-contract.py --check`.
- [x] 2.2 Add the user note and archive this change in the pull request that ships it. Proof: the strict gate passes before and after.
