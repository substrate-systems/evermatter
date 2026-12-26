## Why

Image OCR has no limit. A personal install can list many models, and a picture is then read with all of them in one pass. On some pictures such a pass runs for a very long time. It uses more than one processor core, every picture behind it waits, and it starts again from zero after each restart of the service.

## What Changes

- Each OCR pass gets one fixed limit of 1,800 seconds of processor time, whatever its models and the size of the picture. A small picture can be full of text, and some scripts take long with one model too, so a limit by models or size would stop healthy passes. The limit is wide on purpose: a late stop costs waiting time, a false stop costs text. Script detection, which reads no text, has 300 seconds. All passes of one picture, script detection included, have the time of two passes.
- A pass that hangs is one whose processor time did not grow over ten minutes of looks. Looks are counted and not the clock, so the time that a machine sleeps does not count, and a pass that gets little of a crowded machine goes on. A look that cannot measure counts for nothing. While none can, the clock ends the pass after four times its limit.
- Tesseract runs on one thread and at a low priority. The media process already lowers its own priority and Tesseract inherits it, so a pass is lowered only when its caller was not.
- A pass that reaches its limit or hangs is ended with its child processes, and so is a pass whose media process is asked to end by a plain SIGTERM. When it was the pass with all listed models, the picture is read the short way, inside what is left of its limit: with the listed models whose name or letters match the detected script, or with the installed ones when no listed model matches, and beside them with the installed vertical models that match. Without a detected script, or when no installed model for horizontal text matches it, the first listed model reads the picture. The short way never repeats the stopped pass: when the list holds only models of the detected script, there is none. When one pass is stopped and others finish, the best finished one is stored.
- An incomplete reading says so: in one line at the start of the page's extracted text, in the engine label, in the media status, and in the label of a search result. The line says that the reading was stopped or cut short, and what can read the rest. It offers more time only where the larger limit was not used yet. After that limit, or at the end of the time for one job, it names a smaller or cut picture or page, and fewer listed models where they can help. A search does not find a page by the line, and a governed search labels its hit of the full text as an ordinary one does.
- An incomplete picture gets no second reader. That reader's thresholds were set on the whole pass with all listed models, so they say nothing about a partial one.
- A reading that a person asks for, by a retry or a reprocess, takes the full way with four times the limit. One request buys one such reading: once its start is noted, a restart, a crash or a deferral ends the right, and a return before that keeps it. When it is stopped and gave no text, the job is blocked without another try. An incomplete text never replaces a complete one.
- A picture that used the time of a whole pass and gave no text is blocked for a person at once, as `reading_limit`, because another try would only use the time again. The end of the time for one job, below, is the exception. One whose passes hung before that is tried once more, without the pass with all listed models where there is one, and then blocked. When the list holds only models of the detected script, that second try reads nothing. The message names what was seen: a hang, or the end of the time. That of a document names what ended its last stopped page.
- A restart that cuts a reading whose start is noted is counted on its row. The queue takes the rows with fewer cuts first, so a picture that each restart cuts holds no other picture of its rank up. From the third cut it takes the short way. It is never blocked for restarts. A finished reading or a person's request clears the count, a new release does not, and the status names it when it is not 0.
- The start of a reading is a new write to the media ledger, and only a note. When it cannot be written, because another process holds the ledger or for another reason, the reading goes on without it. The result of a picture or a document, and the verdict of a stopped reading, wait for the ledger at least a minute longer than other writes do.
- In a cell the supervisor's watchdog ends a job by the clock and loses what it read. The OCR of a picture therefore ends after three quarters of that time, with what its finished passes read. When nothing was read by then, the picture is tried once more, because this limit runs by the clock and depends on the load of the machine. After that the job is over the deployment's budget, as after watchdog stops, and returns by itself when the job timeout grows.
- A scanned page of a document keeps what a finished pass read. The document says at its start and at the page that the page was stopped. A document of which no page could be read is blocked or failed and never stored as one without text.
- `doctor` gives the number of incomplete pictures and documents of a vault in store mode and names the first of them.

No setting is added.

## What it costs

- A picture whose passes work without an end uses up to about one hour of processor time, once. On a personal install no start and no new release reads it again by itself: it is incomplete or blocked. The other pictures wait for it. The limit is processor time at a low priority, so on a busy machine that wait can be much longer than an hour.
- A restart during the reading loses what was read, and the reading begins again, behind the other pictures.
- A picture that a person asks for can use up to four hours of processor time, and so can each scanned page of a document.
- Where nothing can measure the processor time, the clock ends a pass after two hours and the passes of a picture after four.

## Limits of this change

- As before this change, a ledger that another process holds for longer than those waits can lose a reading or fail its job, and it can count as a restart or as a crash.
- A picture whose reading was stopped gets its picture vector on the next try, and none when it is blocked.
- A start that could not be noted may count a cut too few, or give a request its larger limit again.
- The short way finds a model by its name and its letters. Script detection says `Korean`, while the script model is called `Hangul`, and it says `Japanese`, while the letters of the Japanese language packs have other names. A Korean picture, and a Japanese one when only language packs are installed, therefore find no match, and the first listed model reads them.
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
- The governed projection of an incomplete page gains a field with its label. Other pages get no such field.
- A picture whose passes stay within the limits is read by the same passes with the same arguments as before.
