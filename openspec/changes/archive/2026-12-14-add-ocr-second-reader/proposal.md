## Why

The always-read Tesseract pass from `add-multilingual-ocr` reads non-Latin picture text that script routing missed. It can still read Japanese and Cyrillic photo text poorly. It can keep few of a photo's words, and it can read Japanese text as stray Latin letters. A person then cannot find the photo by its words.

This change adds RapidOCR as a second reader. RapidOCR runs PaddlePaddle's OCR models on ONNX Runtime. Screens on public multilingual pages and a private cost check on a copy of a real picture set informed this shape. Their results are kept privately. A held-out check and a load proof decide which scripts ship.

The owner chose this reader for Japanese and Russian, on personal installs only. Thai stays with Tesseract.

## What Changes

- A personal install can turn on a second OCR reader for pictures. Tesseract's always-read pass runs first.
- The second reader reads a picture again when the always-read pass read at least one word and kept a share of them below a recogniser's threshold. Each recogniser has its own threshold.
- The second reader is RapidOCR, pinned, on ONNX Runtime CPU. One text-detector pass feeds a Japanese-capable recogniser and a Cyrillic recogniser.
- A recogniser's text replaces Tesseract's kept text only when all three conditions hold:
  - its own text is mostly in its script, Japanese or Cyrillic;
  - that text passes the recogniser's guard, so a few stray characters never replace text;
  - Tesseract's own reading is mostly in that same script, mostly in a script that the entry lets that recogniser replace, or holds no letter.
  Otherwise Tesseract's text stays. Latin is replaceable for a recogniser only where the tuning pages show the need and its guard removes the noise that it makes on a copy of real pictures. Text that is mostly Latin or Han never replaces anything, and Han counts as Japanese only with enough kana. A picture that Tesseract reads mostly as Han, Thai, Arabic or Devanagari keeps Tesseract's text.
- When the second reader replaces the text, Tesseract's whole text moves to `## Low-confidence OCR`, outside search. `ocr_confidence` stays Tesseract's mean word confidence.
- Each recogniser's script, threshold, guard values and replaceable scripts, the kana share and the limits live in the second reader's pinned entry in `media_models.json`. One setting, `EXOMEM_OCR_SECOND_READER`, turns the reader on or off, or narrows it to some of those scripts. The shipped entry enables only the scripts that pass the held-out check.
- The second reader keeps its models loaded in one reader process for the life of the media child. It scales each picture to at most 2000 pixels on its longer side. A read stops at a timeout for each picture, or when the reader process fails. A stopped picture keeps Tesseract's text. These limits work on every platform.
- The detector and the Japanese-capable recogniser come from the pinned RapidOCR wheel, checked by SHA-256. The Cyrillic recogniser is PaddlePaddle's official ONNX export, pinned by revision, and ships as one served artifact through the existing served-models path. RapidOCR never downloads a model.
- The extraction engine label records the outcome: `tesseract+rapidocr-<version>`, `…-kept` or `…-stopped`. The reader computes the version token at run time from the models, the entry's values, the enabled scripts and the word floor. No payload field is added.
- Scanned PDF pages, video scene frames and pictures that OCR routes by script never go to the second reader. Cloud cells ignore the setting.
- `evermatter doctor` reports whether the second reader can run, and why not.
- Pictures already processed keep their text. A reread previews a bounded sample of the pictures that hold OCR text, and runs only after the owner's yes. It reprocesses only the pictures whose text changes.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `multilingual-recall`: adds the second reader, its gate, its replace decision, its pinned entry, its off switch, its limits, its engine label and its doctor report.
- `automatic-media-processing`: "Image OCR Keeps Only Confident Words Searchable" lets the second reader's text replace Tesseract's kept words. Its rules for withheld words and for `ocr_confidence` move, unchanged in meaning, into two requirements of their own. Each requirement then stays within the validator's length limit. Its scenarios stay.

## Impact

- New `src/exomem/ocr_second_reader.py`: the gate, the replace decision, the reader process and the doctor state.
- New reader-process entry module, which loads RapidOCR with explicit model paths.
- `src/exomem/text_scripts.py`: an ISO 15924 code for each declared block, a letter count for each script, and the Japanese grouping by kana share. `src/exomem/find_policy.py` reads the same table, with the same answers.
- `src/exomem/extract.py` and `src/exomem/media_worker.py`: image OCR calls the second reader after the always-read pass, and the worker passes the job's scene-frame signal.
- `src/exomem/media_models.json` and `scripts/build-media-artifacts.py`: one pinned entry and the served Cyrillic artifact.
- `src/exomem/doctor.py`: the `ocr.second_reader` check.
- `pyproject.toml` and `uv.lock`: the `ocr-second-reader` extra, which pins RapidOCR. Its wheel carries the detector and the Japanese-capable recogniser.
- `docs/deployment.md`: how to install the extra and turn on the reader.
- Personal installs that turn it on: each gated picture takes more background worker time, and the reader process holds its models in memory while the media child runs.
