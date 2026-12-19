## 1. Read all detected speech

- [x] 1.1 Read the unread end of each batched window again, within the declared passes, and drop a word that the cut made the engine hear twice. Proof: `tests/test_batched_speech.py` on the installed engine, and `test_a_word_cut_by_the_timestamp_where_the_engine_stopped_is_stored_once`.
- [x] 1.2 Read the end of a declared-language clip in that language, and read it sequentially when the GPU runs out of memory. Proof: `test_the_unread_end_of_a_declared_language_clip_is_read_in_that_language`.
- [x] 1.3 Mark a stretch that gives no text and count it on the sidecar. Proof: `tests/test_batched_speech.py` and the sidecar test for a declared set in `tests/test_media_reprocess.py`.

## 2. Delivery

- [x] 2.1 Add the user note and archive this change in the pull request that ships it. Proof: the strict gate passes before and after.
