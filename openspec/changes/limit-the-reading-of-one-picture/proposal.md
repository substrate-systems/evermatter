## Why

Image OCR has no limit. A personal install can list many models, and a picture is then read with all of them in one pass. On some pictures such a pass runs for a very long time. It uses more than one processor core, every picture behind it waits, and it starts again from zero after each restart of the service.

## What Changes

- Each OCR pass gets a limit in processor time: 60 seconds and 2 more for each megapixel and model, at most 1,800. The picture's size and the number of models are what makes a pass slow. The limit leaves the slowest synthetic page that was measured at least four times what it needs, so a processor of a quarter of the speed still finishes a healthy pass. The whole picture has the time of two passes.
- A pass that hangs is one whose processor time did not grow over ten minutes of looks. Looks are counted and not the clock, so neither a crowded machine nor one that slept ends a healthy pass.
- Tesseract runs on one thread and at a low priority. The media process already lowers its own priority and Tesseract inherits it, so a reading is lowered only when its caller was not.
- A pass that reaches its limit is ended with every child of its own. When it was the pass with all listed models, the picture is read once more with the models of its detected script, inside what is left of its limit. What a finished pass read is kept.
- An incomplete reading says so: in one line at the start of the page's extracted text, in the engine label, in the media status, and in the label of a search result. The line names the action that reads the file again. No search finds a page by it.
- An incomplete picture gets no second reader. That reader's thresholds were set on the whole pass with all listed models, so on a partial one they would replace a right text or keep a wrong one.
- A reading that a person asks for, by a retry or a reprocess, takes the full way with four times the limit. No automatic try has the larger limit. An incomplete text never replaces a complete one.
- After two crashes of the media process under one release a picture takes the short way. The first try after a new release takes the full way again. A picture that no pass could read in two tries is blocked for a person, as `reading_limit`.
- In a cell the supervisor's watchdog ends a job by the clock and loses what it read. The OCR of a picture therefore ends after three quarters of that time.
- A scanned page of a document keeps what a finished pass read. The document says at its start and at the page that the page was stopped. A document of which no page could be read is blocked or failed and never stored as one without text.

No setting is added.

## Capabilities

### Modified Capabilities

- `automatic-media-processing`: seven requirements are added, and the requirement on the searchable words of image OCR allows the line of an incomplete reading.
- `multilingual-recall`: the requirement on one configured model list says what holds while the combined pass applies, and a new one describes the short way by the detected script.

## Impact

- Code: `ocr_process.py` (new: runs, measures and ends one program on each platform), `ocr_models.py`, `ocr_facts.py`, `extract.py`, `media_jobs.py`, `media_worker.py`, `media_store.py`, `media_readings.py`, `preserve.py`, `find_types.py`, `picture_terms.py`, `semantic_segments.py`.
- Stored data: the media ledger's `jobs` table gains two columns, `readings_unread` and `full_reading`. The ledger is rebuildable. An older release ignores both, and a row without them starts in full.
- The engine label of an incomplete reading gains the part `+incomplete`, which an older release reads as an ordinary label.
- The text of a picture whose passes stay within the limits is unchanged.
