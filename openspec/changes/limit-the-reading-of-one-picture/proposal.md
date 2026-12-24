## Why

Image OCR has no limit. A personal install can list many models, and a picture is then read with all of them in one pass. On some pictures such a pass runs for a very long time. It uses more than one processor core, every picture behind it waits, and it starts again from zero after each restart of the service.

## What Changes

- Each OCR pass gets a limit in processor time: a base, an amount for each megapixel, and a ceiling. A busy machine therefore does not stop a healthy pass. A limit on the clock, four times as long, ends a pass that hangs without working.
- The whole picture gets one limit over script detection, all passes and the second reader.
- Tesseract runs on one thread and at a low priority. The media process already lowers its own priority and Tesseract inherits it, so a reading is lowered only when its caller was not.
- A pass that reaches its limit is ended with every child of its own. When it was the pass with all listed models, the picture is read once more with the models of its detected script, inside what is left of its limit. What a finished pass read is kept.
- An incomplete reading says so: in one sentence at the start of the page's extracted text, in the engine label, and in the label of a search result.
- A picture whose reading was begun twice and never ended takes the short way on the third start. A picture that no pass could read in two tries is blocked for a person, as `reading_limit`. A restart in the first seconds of a reading is not counted.
- A scanned page of a document that loses a pass to its limit counts as a page that Tesseract refuses, and the document goes on.

No setting is added. The limits depend on the picture's size and hold for every install.

## Capabilities

### Modified Capabilities

- `automatic-media-processing`: six requirements are added, and the requirement on the searchable words of image OCR allows the sentence of an incomplete reading.

## Impact

- Code: `ocr_process.py` (new: runs, measures and ends one program on each platform), `ocr_models.py`, `ocr_facts.py`, `extract.py`, `ocr_second_reader.py`, `media_jobs.py`, `media_worker.py`, `media_readings.py`, `picture_terms.py`, `semantic_segments.py`.
- Stored data: the media ledger's `jobs` table gains two counters, `readings_begun` and `readings_unread`. The ledger is rebuildable. An older release ignores both.
- The engine label of an incomplete reading gains the part `+incomplete`, which an older release reads as an ordinary image label.
- The text of a picture whose passes stay within the limits is unchanged.
