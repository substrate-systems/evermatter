# Tasks

The tasks run in this order. No task reads a held-out page before task 1 records its values. Nothing is published before tasks 3 and 4 pass.

## 1. Fix the entry's values before any held-out run

- [x] 1.1 Record the pinned RapidOCR version, its wheel hash from the lock file, and the SHA-256 of the wheel's detector and Japanese-capable recogniser. Fetch PaddlePaddle's official ONNX export of the Cyrillic recogniser, pinned by revision. Record its source, revision, SHA-256, licence page and the character list from its `inference.yml`. Every later task uses these bytes.
  Outcome: same bytes as the screens ran, for the detector, the Japanese-capable recogniser, the Cyrillic recogniser and the character list.
- [x] 1.2 Re-run the shared reader on the cost check's read-only copy, on the pictures that pass the gate at the top of the threshold grid. Use the side limit, the region floor, two threads and the classifier off. Record privately, as numbers only, for each picture:
  - Tesseract's kept share and main script;
  - each recogniser's confident letter count by script, kana share and length-weighted score;
  - the read time.
  Then a vision-model agent lane on the owner's own model subscription views each picture whose text a recogniser would replace, without the readers' output. It records each picture's main visible script privately.
  Outcome: the private record and the labels it needed exist and hold no picture text.
- [x] 1.3 Apply the selection rules of design decisions 1 to 5 to the tuning pages and the record of 1.2. Set each recogniser's threshold, guard values and replaceable scripts, and the kana share and the timeout. Record the values in this file, and commit them before task 3 starts.
  Outcome: the commit that ticks this task records these values in `media_models.json`. No held-out page was read.
  - The tuning pages count as the product reads them: Tesseract's side comes from the product's image OCR, which turns a photo upright by its EXIF orientation.
  - Japanese: threshold 0.5; guard 1 letter, score 0.5; replaces Latin (all three conditions of decision 3 hold).
  - Cyrillic: threshold 0.8; guard 1 letter, score 0.5; replaces no Latin, because no Cyrillic tuning page that Tesseract reads mostly as Latin has a gaining replacement.
  - Kana share: half the lowest key kana share of the Japanese tuning pages, rounded down to two places.
  - Read timeout and start timeout: each at least three times the slowest read or start on the copy.
  - Neither guard took its ceiling: each takes the smallest values that decision 4 allows, and a minimum score at the region floor removes nothing. Held-out rule 6 decides whether replacing Latin holds.

## 2. Build behind the off switch

- [x] 2.1 In `text_scripts`, give each declared block its ISO 15924 code, and add a letter count for each script with the Japanese grouping by kana share. Make `find_policy._letter_script` read the same table. Verify:
  - the existing `dominant_script` and reranker gate tests pass unchanged;
  - a test covers Japanese text, Han with one stray kana, and punctuation from the CJK blocks.
  Evidence: `tests/test_text_scripts.py` (Japanese text, Han with one stray kana, CJK punctuation, the table that `find_policy` reads); the existing `dominant_script` and reranker gate tests pass unchanged.
- [x] 2.2 Add the `ocr-second-reader` entry to `media_models.json` with the values from task 1. Build the Cyrillic artifact with `scripts/build-media-artifacts.py` into the local artifact directory, and do not publish it. Verify:
  - `media_models.check_entry` passes;
  - the version token changes when an entry value, the enabled scripts or the word floor changes.
  Evidence: the entry holds the values of task 1.3 and no `provisional` marker; `media_models.check_entry` passes; `tests/test_ocr_second_reader.py` covers the version token.
- [x] 2.3 Add the `ocr-second-reader` extra with RapidOCR pinned. Verify that `uv lock` resolves it together with the `media` and `embeddings` extras on every supported Python version, and that the Cloud image build does not install it.
  Evidence: `uv lock --check` passes; `uv export --extra ocr-second-reader --extra media --extra embeddings` resolves for Python 3.11, 3.12 and 3.13; `tests/test_ocr_second_reader.py::test_no_extra_the_cloud_image_installs_pulls_in_rapidocr`.
- [x] 2.4 Run the reader in one reader process for the life of the media child. It loads every model by explicit path, with the classifier off, the side limit and the entry's thread count. The media child bounds the reply's size and checks its shape. Verify:
  - two gated pictures in one media child load the models once;
  - a wheel model file whose SHA-256 differs from the entry, or another RapidOCR version, keeps the reader off and the label `tesseract`;
  - with the Cyrillic artifact missing and the served-models release out of reach, the Cyrillic recogniser does not run and RapidOCR downloads no model.
  Evidence: `tests/test_ocr_second_reader.py`: the shared reader process, the other version and wheel-file cases, the missing-artifact case. A real-model run through the reader process read a Japanese and a Cyrillic picture with network connects blocked.
- [x] 2.5 Apply the gate and the replace decision after the always-read pass. Verify with tests:
  - a gated picture whose Japanese text passes the guard, and that Tesseract read mostly as Latin letters, is replaced when the entry lets that recogniser replace Latin, and `## Low-confidence OCR` holds Tesseract's whole text;
  - only the recognisers whose threshold is above the kept share read;
  - a well read picture, a picture with no word, a scene frame whose sidecar carries `parent_media`, a scanned PDF page and a picture under script routing do not start the reader process;
  - these keep Tesseract's text: text under the guard's minimum letters, Han with kana below the share, mostly Latin output, Cyrillic output over a Japanese reading, Cyrillic output over a Latin reading when Latin is not replaceable for it, and a Tesseract reading that is mostly Devanagari or Thai.
  Evidence: `tests/test_ocr_second_reader.py`, "The gate" and "The replace decision" sections, and the worker-level replaced-picture test that finds the picture by the second reader's words.
- [x] 2.6 Stop a read at each limit. Use a stand-in reader process, not the model, on each platform that CI runs. Verify that each case completes the picture with Tesseract's text and the `-stopped` label, queues no new job, and that the next gated picture starts a new reader process:
  - a reader process that runs past the timeout;
  - a reader process that exits with an error;
  - a malformed reply.
  Evidence: `tests/test_ocr_second_reader.py::test_a_stopped_read_keeps_tesseracts_text_and_the_next_picture_starts_a_new_reader_process`, one case for each stop, with a Python stand-in process that runs on each CI platform, and `test_a_stopped_picture_completes_and_queues_no_new_job`.
- [x] 2.7 Record the three label forms. Verify `ocr_text_available` for each form, that `OcrFacts.from_payload` reads the payload unchanged, and that the longest label fits 256 bytes.
  Evidence: `tests/test_ocr_second_reader.py::test_every_label_reads_as_image_ocr_fits_its_bytes_and_a_release_from_before_reads_it`.
- [x] 2.8 Keep the off switch. Verify that:
  - with the setting unset, image OCR text and labels match the always-read pass alone;
  - a Cloud cell ignores the setting;
  - a list that names only `cyrillic` runs no Japanese-capable recogniser;
  - an install without the extra keeps the label `tesseract`.
  Evidence: `tests/test_ocr_second_reader.py`, "The off switch and the install" section.
- [x] 2.9 Add the `ocr.second_reader` doctor check. Verify each result: pass, a missing extra, another RapidOCR version, a missing artifact, a model file whose SHA-256 differs, a script name that the entry does not ship, an always-read list that does not apply, and a Cloud cell.
  Evidence: `tests/test_ocr_second_reader.py`, "The doctor" section, one test for each result.
- [x] 2.10 Replay the tuning pages through the product. Verify that its replace decisions and texts match the result of the selection in task 1.3.
  Evidence: a replay of every tuning page through the product's image OCR with the reader on: each replace decision matches the selection, and each replaced text matches the winning recogniser's confident text apart from image-decoding differences between Pillow and OpenCV.
- [x] 2.11 Document the extra, the setting and the reread in `docs/deployment.md`, and add a user note.

## 3. Held-out check

- [x] 3.1 Run the held-out check in the design with the local artifact, its protocol fixed and recorded before the run. Judge rules 5 and 6 on each script's own arm and rule 7 on the arm with every passing script. Narrow the entry to the scripts that pass. Record the verdicts here and the run files privately.
  Outcome: japanese passes rules 5 and 6 on its own arm; cyrillic passes rules 5 and 6 on its own arm. Rule 7 was judged on the arm with both scripts and passes. Both short-text strata ran: Japanese and Cyrillic short text from a keyed public set. The shipped scripts are japanese and cyrillic, so the entry keeps both. The Latin-text photos that pass the Japanese gate fell short of the design's count after the pre-registered draws; no protected input was replaced. Not measured: vertical Japanese, Traditional Chinese, Korean, and short Cyrillic text outside that set.

## 4. Load proof

- [x] 4.1 Run the load budget in the design on a read-only copy of a real picture set, with the local artifact, the values from task 1 and the scripts that passed task 3. Record the peak resident memory after each model load and after the detector and each recogniser read a picture. Reuse the labels of task 1.2, and have the vision-model agent lane label any replaced picture that they do not cover. When rule 1, 2, 3 or 4 fails, drop the script that the design names for that rule, and run task 4 again. When rule 3 fails and the detector set the peak, stop: the reader fails as a whole. Record the verdict here. Record the numbers privately: the added time, the latency ratio interval, the peak memory by stage, the stops by cause, the Latin replacements and the gate and replace rates.
  Outcome: with japanese and cyrillic enabled, rules 1, 2, 3 and 4 pass. No script left the entry, so task 4 ran once. No picture of the copy was replaced, so no label was needed.

## 5. Publish the served artifact

- [x] 5.1 When Cyrillic passed tasks 3 and 4, publish the Cyrillic artifact that they measured on the served-models release, and pin its digest and asset digest. Verify that `media_models.check_entry` passes and that an empty artifact directory acquires the artifact through `media_models.ensure_media_model`. When Cyrillic did not pass, remove the artifact from the entry.
  Outcome: Cyrillic passed tasks 3 and 4. The measured artifact is published on the served-models release with its asset digest pinned. `check_entry` passes, and an empty artifact directory acquires the artifact and verifies its digest. The drift test of the unpublished pin is removed, because the asset digest now vouches for the bytes.

The pull request merges only after tasks 3, 4 and 5 are done.

## 6. Installed acceptance

- [x] 6.1 After the release, on a personal install that uses the always-read list, install the extra, set `EXOMEM_OCR_SECOND_READER=on` and restart. Confirm that `evermatter doctor` passes `ocr.second_reader` and names the shipped scripts.
  Outcome: on the installed release with the `media` profile, `ocr.second_reader` passes and names japanese and cyrillic. `docs/deployment.md` now gives the launcher refresh that installs the extra after an upgrade from an older launcher, and `evermatter warm` fetches the served artifact that the check otherwise reports missing.
- [x] 6.2 In a disposable vault, process at least three public pictures for each shipped script whose text the second reader replaces. For each picture, choose a word that the stored text holds and the always-read pass's kept text lacks. Verify that `search_memory` finds the picture by that word, and that its label names the second reader.
  Outcome: on the installed release, the pictures for each shipped script were replaced, each labelled `tesseract+rapidocr-<token>`, and `search_memory` found each by a word that Tesseract's whole text lacks.

## 7. Existing pictures

- [x] 7.1 When the always-read reread of `add-multilingual-ocr` has not run, combine the two rereads into one preview and one reread. Select completed pictures that are not scene frames, that hold stored OCR text, and whose label does not name the current version token or ends in `-stopped`. Read a seeded random sample of at most 300 of them read-only. Show the owner the estimated number of pictures whose stored text would change, which is also the number of prior extraction pages, with its interval. Show samples of the text before and after, and the estimated worker time.
  Outcome: the two rereads ran as one. A seeded read-only sample gave the owner the estimated count with its interval, before-and-after samples and the worker time, and the owner approved the reread.
- [x] 7.2 After the owner's yes, read every selected picture read-only, and reprocess in batches with the `reprocess` media operation only the pictures whose stored text would change. Verify that no unchanged picture gains a prior extraction page, and that `search_memory` finds a sample of the changed pictures by a word that the new text holds and the earlier text lacked.
  Outcome: the pictures whose text would change were reprocessed in batches, and the unchanged control pictures gained no prior extraction page. Reprocessing writes that page even when the text comes back the same, so the read-only preview is what prevents it. `search_memory` in keyword mode found the sampled changed pictures by words that only the new text holds. In its default mode, a search limited to images can miss an exact word; that is a search defect outside this change. A picture whose reprocess ends without a result keeps its earlier text.
