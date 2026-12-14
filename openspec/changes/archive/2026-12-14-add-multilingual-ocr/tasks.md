# Tasks

## 1. Always-read model list

- [x] 1.1 Read each picture once with the installed listed models, matched by full or base name, leaving out vertical and missing models; route by script otherwise, on Cloud and for PDF pages. Verify `tests/test_extract.py::test_an_always_read_list_reads_each_image_once_with_its_installed_horizontal_models` and `tests/test_ocr_confidence.py::test_a_scanned_pdf_page_keeps_all_of_its_text`.
- [x] 1.2 Report the reading, missing and unlisted models in `evermatter doctor` (`ocr.always_langs`). Verify `tests/test_extract.py::test_doctor_names_always_read_models_that_are_not_installed`.
- [x] 1.3 Document the setting and its packs in `docs/deployment.md`.

## 2. Proof before merge

The pull request merges only after 2.1 and 2.2 pass.

- [x] 2.1 Run the held-out check in the design, with its protocol fixed and recorded before the run. Record the verdict here and the run files privately.
  Outcome: the held-out check passed.
- [x] 2.2 Check the load budget in the design on a copy of a real picture set. Record the verdict here and the numbers privately.
  Outcome: the per-picture worker time passed. The search-latency rule did not pass as written, for a cause outside this change. The owner accepted the result and ruled to merge on 2026-12-04.

## 3. Installed acceptance

- [x] 3.1 On a personal install, install the listed models, set the variable and confirm `evermatter doctor` passes `ocr.always_langs`.
  Outcome: with the listed models installed, `ocr.always_langs` passes.
- [x] 3.2 Process five public non-Latin pictures in a disposable vault. Verify each is found by its own words through `search_memory`.
  Outcome: Arabic, Russian, Hindi and Thai public pages were found by their own words on 0.226.0. Tesseract alone kept too few words of the Japanese page; on 0.228.0 with the second reader on, the same page was found by its own words.

## 4. Existing pictures

- [x] 4.1 Select completed pictures with stored OCR confidence under the word floor, low-confidence text or no OCR words, and show the owner the count, samples and estimated worker time.
  Outcome: merged into task 7.1 of `add-ocr-second-reader`, as that task directs. Its selection holds every completed picture with stored OCR text, including text under the word floor. Pictures without stored OCR words stay out of it, and the always-read pass has not reread them. The owner saw the count, samples and worker time there.
- [x] 4.2 After the owner's yes, reprocess them in batches through the per-file reprocessing. Verify a sample is found by its non-Latin words.
  Outcome: done as part of task 7.2 of `add-ocr-second-reader`. `search_memory` found the sampled non-Latin pictures by words in their own script, in keyword mode.
