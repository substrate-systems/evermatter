## ADDED Requirements

### Requirement: Reading One Picture Has A Limit

Each OCR pass SHALL have a limit in processor time that grows with the picture's size up to a ceiling, and a limit on the clock of four times that. Script detection, all passes and the second reader of one picture SHALL share one limit for the whole picture. A pass that reaches a limit SHALL be ended together with every process that it started. A pass within its limits SHALL give the text it gave without them.

#### Scenario: A pass works without an end

- **WHEN** a pass uses processor time up to its limit
- **THEN** the pass and its child processes are ended
- **AND** the pictures behind it are read

#### Scenario: A pass hangs without working

- **WHEN** a pass uses no processor time and reaches its limit on the clock
- **THEN** the pass and its child processes are ended

#### Scenario: A busy machine slows a healthy pass

- **WHEN** a pass waits for the processor longer than its limit in processor time, and its limit on the clock is not reached
- **THEN** the pass goes on

#### Scenario: The second reader runs late

- **WHEN** the second reader reads a picture whose whole limit ends before the reader's own timeout
- **THEN** the read stops at the end of the picture's limit and the page keeps Tesseract's text

### Requirement: OCR Yields To Other Work

Tesseract SHALL run on one thread and at a low priority on every platform that supports it. A reading whose caller already runs at that priority or a lower one SHALL NOT be lowered again.

#### Scenario: The media process already runs at a low priority

- **WHEN** the media process, which lowered its own priority, starts a pass
- **THEN** the pass runs at the priority of the media process

### Requirement: A Stopped Picture Is Read The Short Way

When the pass with all listed models reaches its limit, the picture SHALL be read once more with the models of its detected script only, inside what is left of the picture's limit. When one pass is stopped and another finished, the finished one SHALL be kept. Its text is an incomplete reading. A scanned document page that loses a pass to a limit SHALL be treated as a page that Tesseract refuses.

#### Scenario: The pass with all models is stopped

- **WHEN** the pass with all listed models reaches its limit and the pass with the script's models finishes
- **THEN** the page holds the text of the second pass, marked as incomplete

#### Scenario: A scanned page reaches the limit

- **WHEN** a pass over one page of a scanned document reaches its limit
- **THEN** that page is named as refused and the other pages are stored

### Requirement: An Incomplete Reading Says So

The page of an incomplete reading SHALL open its extracted text with a sentence that says the text is incomplete and why. Its engine label SHALL carry the part `incomplete`. The label of a search result for that picture's text SHALL say that the text is incomplete.

#### Scenario: A person or an agent meets the text

- **WHEN** the page of an incomplete reading is read, or a search finds a word of its text
- **THEN** the page's extracted text opens with the sentence, and the search result's label says that the text is incomplete

#### Scenario: An incomplete reading holds no word

- **WHEN** the short way finishes and reads no word
- **THEN** the page holds the sentence and does not say that no text was detected

### Requirement: An Interrupted Reading Does Not Start Again For Ever

A reading that has run for several seconds SHALL count as begun until it ends. After two readings that began and never ended, or two crashes of the media process under the picture, the next reading SHALL leave out the pass with all listed models, and its text SHALL be marked incomplete. A restart in the first seconds of a reading SHALL NOT be counted.

#### Scenario: The third start

- **WHEN** a restart or a crash cut off two readings of one picture that had begun
- **THEN** the third start reads the picture with the models of its detected script only

#### Scenario: A restart costs an ordinary picture nothing

- **WHEN** the service restarts in the first seconds of a reading, any number of times
- **THEN** the next start reads the picture with all listed models

### Requirement: A Picture That Cannot Be Read Within Its Limits Waits For A Person

When no pass ended within the limits, the picture SHALL return to the queue for one more try, which takes the short way. After the second such try the job SHALL be blocked as `reading_limit`, with its reason and the action that starts it again. A restart SHALL NOT count as a try. A retry, or a new request for a reprocess, SHALL start the counts again.

#### Scenario: Two tries read nothing

- **WHEN** no pass ends within the limits in two tries
- **THEN** the job and the page are blocked, name the limit as the reason and tell the person to retry
- **AND** the picture is not read again by itself

#### Scenario: A person retries

- **WHEN** a person retries a picture that is blocked as `reading_limit`
- **THEN** it returns to the queue and is read with all listed models

## MODIFIED Requirements

### Requirement: Image OCR Keeps Only Confident Words Searchable

Image OCR, video scene frames included, SHALL keep in `## Extracted text` only the words whose Tesseract confidence is at or above a configured floor, with the spacing of Tesseract's text output. When the second OCR reader replaces a picture's text, it SHALL hold the second reader's confident text instead. An incomplete reading's sentence SHALL precede it. The floor SHALL default to 70 on Tesseract's 0-100 scale; a floor of 0 SHALL keep every word searchable. PDF page OCR SHALL be unchanged.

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
