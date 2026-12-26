## ADDED Requirements

### Requirement: Reading One Picture Has A Limit

Each OCR pass SHALL have one fixed limit in processor time, 1,800 seconds, whatever its models and its picture; script detection SHALL have 300. All passes of a picture, detection included, SHALL have the time of two passes. A pass that reaches its limit or hangs SHALL be ended with its child processes. A pass hangs when its processor time does not grow over ten minutes of looks; the looks are counted, not the clock. A look that cannot measure SHALL NOT count as one without work.

#### Scenario: A healthy pass

- **WHEN** a pass ends within its limits
- **THEN** the picture is read by the same passes with the same arguments as without limits

#### Scenario: A pass works without an end

- **WHEN** a pass uses processor time up to its limit
- **THEN** the pass and its child processes are ended
- **AND** the pictures behind it are read

#### Scenario: A pass hangs without working

- **WHEN** the processor time of a pass does not grow over ten minutes of looks
- **THEN** the pass and its child processes are ended

#### Scenario: Nothing measures the pass

- **WHEN** no look can measure the processor time of a pass for four times its limit on the clock
- **THEN** the pass is ended

#### Scenario: The kernel ends the pass

- **WHEN** the kernel ends a pass at its processor limit
- **THEN** the pass counts as stopped at its limit, not as failed

#### Scenario: A busy machine slows a healthy pass

- **WHEN** a pass gets little of the processor for hours and its processor time still grows
- **THEN** the pass goes on

#### Scenario: A watchdog ends jobs by the clock

- **WHEN** the supervisor's watchdog bounds the time of a job and the OCR of a picture is still working after three quarters of it
- **THEN** the OCR ends by itself, and the text of its finished passes is stored

#### Scenario: The time of a job ends before anything is read

- **WHEN** the OCR of a picture ends for that reason in two tries and read nothing
- **THEN** the job is over the deployment's budget and returns by itself when the job timeout grows

### Requirement: OCR Yields To Other Work

Tesseract SHALL run on one thread and at a low priority. A pass whose caller already runs at that priority or a lower one SHALL NOT be lowered again.

#### Scenario: The media process already runs at a low priority

- **WHEN** the media process, which lowered its own priority, starts a pass
- **THEN** the pass runs at the priority of the media process

### Requirement: A Stopped Picture Is Read The Short Way

When the pass with all listed models is stopped, the picture SHALL be read by its detected script, as `multilingual-recall` says, inside what is left of its limit. When that reading would only repeat the stopped pass, there SHALL be none. When one pass is stopped and others finish, the best finished one SHALL be stored, as an incomplete reading. An incomplete reading SHALL get no second OCR reader, because that reader's thresholds were set on whole readings.

#### Scenario: The pass with all models is stopped

- **WHEN** the pass with all listed models reaches its limit and the pass with the script's models finishes
- **THEN** the page holds the text of the second pass, marked as incomplete
- **AND** the second OCR reader does not run for that picture

#### Scenario: Only one model is listed

- **WHEN** the only listed model reads the detected script and its pass is stopped
- **THEN** the picture is not read with that model or with a vertical model again, and its job is blocked when it used the time of a whole pass

### Requirement: An Incomplete Reading Says So

The page of an incomplete reading SHALL open its extracted text with a line that says that the text is incomplete, that the reading was stopped or cut short, and what can read the rest. It SHALL offer more time only when the larger limit was not used yet. Its engine label SHALL carry the part `incomplete`. The media status and the label of a search result, governed ones with the full text included, SHALL say that the text is incomplete. A search SHALL NOT find a page by that line.

#### Scenario: A person or an agent meets the text

- **WHEN** the page of an incomplete reading is read, or a search finds a word of its text
- **THEN** the page's extracted text opens with the line, and the search result's label says that the text is incomplete

#### Scenario: A governed search finds the text

- **WHEN** a governed search returns the full text of an incomplete reading
- **THEN** its result has the same label as in an ordinary search

#### Scenario: The larger limit was used

- **WHEN** a reading with four times the limit, or one that the time for its job ended, is incomplete
- **THEN** the line offers no more time and names a smaller or cut picture or page
- **AND** it names fewer listed models only for a picture that the larger limit stopped, where a list of models is used

#### Scenario: A search names a word of the line

- **WHEN** a search asks for a word that is only in the line
- **THEN** it does not find the incomplete pages

#### Scenario: An incomplete reading holds no word

- **WHEN** the short way finishes and reads no word
- **THEN** the page holds the line and does not say that no text was detected

### Requirement: A Stopped Page Of A Document Is Never Silent

A scanned page that loses a pass to a limit SHALL keep the text of its best finished pass. The document SHALL be an incomplete reading: its opening line names the first 20 stopped pages and the number of the others, and the place of each stopped page says that its reading was stopped. A document of which no page could be read SHALL NOT be stored as completed.

#### Scenario: One page loses a pass

- **WHEN** script detection on one page of a scanned document is stopped and the pass over the page finishes
- **THEN** the page's text is stored, and the document names the page as stopped

#### Scenario: One page is not read at all

- **WHEN** no pass over one page of a document ends within its limit
- **THEN** the page's place says so and the other pages are stored

#### Scenario: No page is read

- **WHEN** no pass over any page of a scanned document ends within its limit
- **THEN** the job is blocked as `reading_limit`, and its reason names what ended the last stopped page

### Requirement: A Picture That Cannot Be Read Within Its Limits Waits For A Person

A picture that used the time of a whole pass and gave no text SHALL be blocked at once as `reading_limit`, with its reason and next action, unless the end of its job's time ended the reading. Then, and when its passes hung before that, it SHALL be tried once more, if no person asked for it, without the pass with all listed models where there is one, and then blocked. After a hang the reason SHALL say that the reading stopped working and SHALL NOT blame the time.

#### Scenario: A picture uses its whole time

- **WHEN** the passes over a picture reach their limits and none gives a text
- **THEN** the job is blocked after this one try
- **AND** no later start and no new release reads the picture again by itself

#### Scenario: Two tries read nothing

- **WHEN** every pass over a picture hangs in two tries
- **THEN** the job and the page are blocked, name the hang as the reason and tell the person how to read the file again
- **AND** the picture is not read again by itself

#### Scenario: The ledger is busy when a reading starts

- **WHEN** the start of the reading of a picture or a document cannot be noted in the media ledger, because another process holds it or the write fails
- **THEN** the reading goes on, and the job is not returned, failed or counted as a crash for it

#### Scenario: The ledger is busy when a result is recorded

- **WHEN** another process holds the media ledger when the result of a picture or a document, or the verdict of its stopped reading, is recorded
- **THEN** that write waits for the ledger longer than other writes do

### Requirement: A Reading That A Person Asks For Has More Time

A retry or a reprocess request SHALL read the file the full way with four times the usual limits, once. When that reading is stopped and gave no text, its job SHALL be blocked without another try. When the file already has a complete text and the new reading is stopped, the complete text SHALL stay and the job SHALL be blocked with its reason.

#### Scenario: A person retries

- **WHEN** a person retries a picture that is blocked as `reading_limit`
- **THEN** it is read with all listed models and four times the usual limits

#### Scenario: A requested reading is interrupted

- **WHEN** the media process is stopped during a requested reading whose start was noted and the job returns by itself
- **THEN** the next try has the usual limits

#### Scenario: A new reading of a complete text is stopped

- **WHEN** a person reprocesses a picture with a complete text and the new reading is incomplete or reads nothing within its limits
- **THEN** the page is unchanged
- **AND** the job is blocked and says that the new reading was not complete

#### Scenario: One request buys one larger reading

- **WHEN** the start of a requested reading was noted and a restart, a crash or a deferral returned its job
- **THEN** the next try has the usual limits
- **AND** a job that returned before that note keeps the larger limits

### Requirement: Restarts That Cut A Reading Hold No Other File Up

A restart that cuts a reading whose start was noted SHALL be counted on its job. Among jobs of the same rank the queue SHALL take those with fewer cuts first. From the third cut a picture SHALL be read by its detected script. No number of restarts SHALL block it. Only a finished reading or a person's request SHALL clear the count, and the media status SHALL name it while it is not 0.

#### Scenario: A restart cuts a reading

- **WHEN** a restart cut the reading of one picture and another picture waits
- **THEN** the other picture is read first

#### Scenario: Restarts cut a reading three times

- **WHEN** a third restart cut the reading of a picture
- **THEN** it is read by its detected script, and the page names the restarts when the text is incomplete

#### Scenario: Upgrades cut a reading

- **WHEN** each start of a new release cuts the reading of the same picture again
- **THEN** the cuts add up as those of other restarts do

## MODIFIED Requirements

### Requirement: Image OCR Keeps Only Confident Words Searchable

Image OCR, video scene frames included, SHALL keep in `## Extracted text` only the words whose Tesseract confidence is at or above a configured floor, with the spacing of Tesseract's text output. When the second OCR reader replaces a picture's text, it SHALL hold the second reader's confident text instead. The line of an incomplete reading SHALL precede it. The floor SHALL default to 70 on Tesseract's 0-100 scale; a floor of 0 SHALL keep every word searchable. PDF page OCR SHALL be unchanged.

#### Scenario: Misread words leave the search fields

- **WHEN** an image is OCR'd and some words score under the floor
- **THEN** `## Extracted text` holds the OCR words at or above the floor, in reading order
- **AND** the other words are in `## Low-confidence OCR`
- **AND** a search for a word that is only in `## Low-confidence OCR` does not match the sidecar

#### Scenario: A photo with no legible text is not indexed by noise

- **WHEN** every word Tesseract reads from a photo scores under the floor, the second reader does not replace its text, and no caption or tags are available
- **THEN** `## Extracted text` is empty, with no placeholder text, and the sidecar records its `ocr_confidence`
- **AND** the sidecar counts as extracted and is not queued again
- **AND** the sidecar stays findable by its title, path and CLIP image vector

#### Scenario: A re-rendered sidecar does not return the withheld words to search

- **WHEN** a completed image sidecar with a `## Low-confidence OCR` section is rendered again and its old body is kept as preserved notes
- **THEN** the withheld words are not in the preserved notes
- **AND** a search for a withheld word does not match the sidecar

#### Scenario: OCR text that holds the section heading stays searchable

- **WHEN** the recognised text of an image contains a line equal to `## Low-confidence OCR`
- **THEN** the text around that line stays in `## Extracted text` and in search

#### Scenario: Existing sidecars are unchanged

- **WHEN** a sidecar extracted before this change has no `ocr_confidence`
- **THEN** its extracted text stays searchable

#### Scenario: The second reader's text replaces the kept words

- **WHEN** the second reader replaces a picture's text
- **THEN** `## Extracted text` holds the second reader's confident text, one region per line, and none of Tesseract's words
- **AND** a search for a word in the second reader's confident text matches the sidecar
