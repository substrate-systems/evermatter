## Why

Image OCR has no limit. A personal install can list many models, and a picture is then read with all of them in one pass. On some pictures such a pass runs for a very long time. It uses more than one processor core, every picture behind it waits, and it starts again from zero after each restart of the service.

## What Changes

- Each OCR pass gets one fixed limit of 1,800 seconds of processor time, whatever its models and the size of the picture. A small picture can be full of text, and some scripts take long with one model too, so a limit by models or size would stop healthy passes. The limit is wide on purpose: a late stop costs waiting time, a false stop costs text. Script detection, which reads no text, has 300 seconds. The whole picture has the time of two passes.
- A pass that hangs is one whose processor time did not grow over ten minutes of looks. Looks are counted and not the clock, so neither a crowded machine nor one that slept ends a healthy pass. A look that cannot measure counts for nothing. While none can, the clock ends the pass after four times its limit.
- Tesseract runs on one thread and at a low priority. The media process already lowers its own priority and Tesseract inherits it, so a reading is lowered only when its caller was not.
- A pass that reaches its limit is ended with every child of its own, and so is a pass whose media process is asked to end. When it was the pass with all listed models, the picture is read once more with the models of its detected script, inside what is left of its limit. What a finished pass read is kept. With one listed model the short way does not repeat the pass that was stopped. Without a detected script it reads with the first listed model.
- An incomplete reading says so: in one line at the start of the page's extracted text, in the engine label, in the media status, and in the label of a search result. The line names what cut the reading. It offers more time only where the larger limit was not used yet, and otherwise names what can work: a smaller or cut picture or page, and fewer listed models where that list is used. No search finds a page by it, and a governed search labels its hit as an ordinary one does.
- An incomplete picture gets no second reader. That reader's thresholds were set on the whole pass with all listed models, so on a partial one they would replace a right text or keep a wrong one.
- A reading that a person asks for, by a retry or a reprocess, takes the full way with four times the limit. One request buys one such reading: once a pass started, a restart, a crash or a deferral ends the right, and a return before that keeps it. No automatic try has the larger limit. An incomplete text never replaces a complete one.
- A picture that used up the time of a whole pass and gave no text is blocked for a person at once, as `reading_limit`, because another try would only use the time again. One whose passes hung without using that time is tried once more, the short way.
- A restart that cuts a reading is counted on its row. The queue takes the rows with fewer cuts first, so a picture that each restart cuts holds no other picture up. From the third cut it takes the short way. It is never blocked for restarts. Only a finished reading or a person's request clears the count, a new release does not, and the status names it when it is not 0.
- When another process holds the media ledger, every write of a job defers it and never fails it. The result of a reading waits for the ledger for about a minute and a half first. When the ledger stays held longer, that reading is lost and the picture is read again; a text that is already on the page is not read again.
- In a cell the supervisor's watchdog ends a job by the clock and loses what it read. The OCR of a picture therefore ends after three quarters of that time. When nothing was read by then, the job is over the deployment's budget, as after a watchdog stop, and returns by itself when the job timeout grows.
- A scanned page of a document keeps what a finished pass read. The document says at its start and at the page that the page was stopped. A document of which no page could be read is blocked or failed and never stored as one without text.

- `doctor` gives the number of incomplete pictures and documents of a vault in store mode and names the first of them.

No setting is added.

## What it costs

- A picture that never ends uses up to one hour of processor time, once, before it stops. The other pictures wait for it during that hour. No start and no new release reads it again by itself: it is incomplete or blocked.
- A restart during the reading loses what was read, and the reading begins again. The picture then waits behind the others, and from the third such restart it takes the short way.
- A reading that a person asks for has four times the limits, so it can use up to four hours.
- Where nothing can measure the processor time, the clock ends a pass after two hours and a picture after four.

## Limits of this change

- Crashes stay as they are: a picture that crashes the reader has no text until a new release or a person returns it.
- A document has the limits of one picture for each page and none for the whole, so a long scanned document can still hold the queue for a long time.
- After a way back to an older release, that release finds a page by the words of its line, because it does not know the line.
- The processor time and the end of a pass on Windows and macOS are not verified on such machines.
- An excerpt that a governance rule allows below the full text carries no label of its own.

## Capabilities

### Modified Capabilities

- `automatic-media-processing`: eight requirements are added, and the requirement on the searchable words of image OCR allows the line of an incomplete reading.
- `multilingual-recall`: the requirement on one configured model list says what holds while the combined pass applies, and a new one describes the short way by the detected script.

## Impact

- Code: `ocr_process.py` (new: runs, measures and ends one program on each platform), `ocr_models.py`, `ocr_facts.py`, `extract.py`, `media_jobs.py`, `media_worker.py`, `media_store.py`, `media_readings.py`, `preserve.py`, `find_types.py`, `picture_terms.py`, `semantic_segments.py`, `doctor.py`, `vault_store/read.py`, and in `governance/` `catalog_publication.py`, `projected_retrieval.py` and `projection_runtime.py`.
- Stored data: the media ledger's `jobs` table gains three columns, `readings_unread`, `full_reading` and `readings_cut`, and one index. The ledger is rebuildable. An older release ignores them, and a row without them starts in full.
- The engine label of an incomplete reading gains the part `+incomplete`, which an older release reads as an ordinary label.
- The governed projection of an incomplete page gains a field with its label. Every other projection is unchanged.
- The text of a picture whose passes stay within the limits is unchanged.
