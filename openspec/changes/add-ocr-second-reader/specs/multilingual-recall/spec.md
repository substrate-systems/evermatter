## ADDED Requirements

### Requirement: The second reader reads a picture again when the always-read pass kept little of it

When the second OCR reader is on, OCR of a picture SHALL run it after the always-read pass only when that pass read at least one word and kept a share of its words, at or above the word floor, below an enabled recogniser's threshold in the pinned entry. Only those recognisers SHALL read. The second reader SHALL NOT run for a scanned PDF page, a video scene frame, whose job sidecar carries `parent_media`, or a picture that OCR routes by script.

#### Scenario: A poorly read photo is read again

- **WHEN** the second reader is on and the always-read pass keeps a share of a photo's words below an enabled recogniser's threshold
- **THEN** that recogniser reads the photo

#### Scenario: Only the recognisers whose threshold is above the kept share read

- **WHEN** a picture's kept share is below the Cyrillic recogniser's threshold and at or above the Japanese-capable recogniser's threshold
- **THEN** the Cyrillic recogniser reads the picture and the Japanese-capable recogniser does not

#### Scenario: A well read picture is not read again

- **WHEN** the always-read pass keeps a share of a picture's words at or above every enabled recogniser's threshold
- **THEN** the second reader does not run
- **AND** the picture keeps the always-read pass's text and the engine label `tesseract`

#### Scenario: A picture with no recognised word is not read again

- **WHEN** the always-read pass recognises no word in a photo
- **THEN** the second reader does not run

#### Scenario: A video scene frame is not read again

- **WHEN** the job's sidecar carries `parent_media` and the always-read pass keeps a share of the frame's words below a threshold
- **THEN** the second reader does not run

#### Scenario: A scanned PDF page is not read again

- **WHEN** OCR reads a scanned PDF page whose words are mostly under the floor
- **THEN** the second reader does not run

#### Scenario: Routing by script keeps the second reader off

- **WHEN** the second reader is on and the always-read list does not apply
- **THEN** OCR routes the picture by script and the second reader does not run

### Requirement: The second reader replaces Tesseract's text only within each recogniser's scripts

A recogniser's confident text, its regions at or above the entry's region floor, MAY replace the always-read pass's text only when it is mostly the recogniser's script, passes that recogniser's guard, and Tesseract's whole reading is mostly that script, a script the entry lets that recogniser replace, or no letter. The highest-scoring such text SHALL replace; otherwise Tesseract's text SHALL stay. Kana and Han SHALL count as Japanese when kana reach the entry's kana share.

#### Scenario: A Japanese photo that Tesseract read as Latin letters gets the second reader's text

- **WHEN** the entry lets the Japanese-capable recogniser replace Latin, Tesseract's reading of a gated photo is mostly Latin letters, and that recogniser's confident text is Japanese and passes its guard
- **THEN** `## Extracted text` holds that recogniser's confident text
- **AND** a search for a Japanese word in that text matches the sidecar

#### Scenario: A poorly read Cyrillic page gets the second reader's text

- **WHEN** Tesseract's reading of a gated page is mostly Cyrillic, and the Cyrillic recogniser's confident text is mostly Cyrillic and passes its guard
- **THEN** `## Extracted text` holds the Cyrillic recogniser's confident text

#### Scenario: A recogniser does not replace a script the entry does not let it replace

- **WHEN** the entry does not let the Cyrillic recogniser replace Latin, Tesseract's reading of a gated picture is mostly Latin, and the Cyrillic recogniser's confident text is mostly Cyrillic and passes its guard
- **THEN** the picture keeps the always-read pass's text

#### Scenario: Cyrillic output does not replace a Japanese reading

- **WHEN** Tesseract's reading of a gated picture is mostly Japanese and only the Cyrillic recogniser's confident text passes its guard
- **THEN** the picture keeps the always-read pass's text

#### Scenario: A few stray characters do not replace text

- **WHEN** a recogniser's confident text for a gated photo holds fewer letters than its guard's minimum
- **THEN** that text does not replace the photo's text

#### Scenario: A Hindi page keeps Tesseract's text

- **WHEN** Tesseract's reading of a gated page is mostly Devanagari and the Japanese-capable recogniser's confident text is Japanese
- **THEN** the page keeps the always-read pass's text

#### Scenario: One stray kana does not make Chinese text Japanese

- **WHEN** the Japanese-capable recogniser's confident text for a gated picture is Han letters with kana below the entry's kana share
- **THEN** the text counts as Han and the picture keeps the always-read pass's text

#### Scenario: Latin output keeps Tesseract's text

- **WHEN** every recogniser's confident text for a gated picture is mostly Latin
- **THEN** the picture keeps the always-read pass's text

#### Scenario: A region under the region floor is dropped

- **WHEN** the second reader replaces a picture's text and scores one of its regions under the region floor
- **THEN** that region's text is in neither `## Extracted text` nor `## Low-confidence OCR`

### Requirement: The pinned model entry holds the second reader's scripts and values

Each recogniser's script, threshold, guard values and replaceable scripts, and the region floor, kana share, limits and model SHA-256 values, SHALL live in the pinned entry. A setting SHALL only turn the second reader on or off or narrow it to some of the entry's scripts. The shipped entry SHALL enable only the scripts that passed the held-out check. The reader SHALL load each model by explicit path after checking its SHA-256, and RapidOCR SHALL never download a model.

#### Scenario: A setting narrows the scripts

- **WHEN** the setting names only `cyrillic` and a gated photo holds Japanese text
- **THEN** no Japanese-capable recogniser reads the photo
- **AND** the photo keeps the always-read pass's text

#### Scenario: A setting cannot add a script

- **WHEN** the setting names `thai`, which the entry does not ship
- **THEN** the second reader reads no picture for Thai
- **AND** the doctor warns and names that value

#### Scenario: A model file differs from the entry

- **WHEN** the SHA-256 of a model file in the installed RapidOCR package differs from the entry
- **THEN** the second reader does not run and the picture keeps the always-read pass's text and the engine label `tesseract`
- **AND** the doctor names the file

#### Scenario: A missing artifact is never replaced by a download from elsewhere

- **WHEN** the Cyrillic recogniser's served artifact is not installed and cannot be acquired
- **THEN** the Cyrillic recogniser does not run and RapidOCR downloads no model

### Requirement: The second reader is off unless a personal install turns it on

The second reader SHALL run only when its setting turns it on, the second-reader extra is installed at the pinned RapidOCR version, and the models of its enabled scripts are installed. Every Cloud cell SHALL ignore the setting. With the setting unset or off, image OCR SHALL be as it is without this change. When the second reader cannot run, OCR SHALL keep the always-read pass's text, and the engine label SHALL NOT name the second reader.

#### Scenario: An unset setting changes nothing

- **WHEN** the second-reader setting is unset
- **THEN** image OCR keeps the always-read pass's text and the engine label `tesseract`

#### Scenario: A Cloud cell ignores the setting

- **WHEN** a Cloud cell's environment turns the second reader on
- **THEN** the second reader does not run on that cell

#### Scenario: The extra is not installed

- **WHEN** the setting is `on`, the extra is not installed, and a gated picture is processed
- **THEN** the picture keeps the always-read pass's text and the engine label `tesseract`

#### Scenario: Another RapidOCR version is installed

- **WHEN** the setting is `on` and the installed RapidOCR version differs from the entry
- **THEN** the second reader does not run and the doctor names both versions

### Requirement: The second reader stays loaded and stops within its limits

The second reader SHALL keep its models loaded in one reader process for the life of the media child and read one picture at a time, at most the entry's side limit on its longer side, with the text-direction classifier off. A read SHALL stop when it passes the entry's timeout, or when the reader process fails or returns malformed output. A stopped picture SHALL keep the always-read pass's text and SHALL NOT be queued again for that stop.

#### Scenario: Two pictures share one model load

- **WHEN** one media child processes two gated pictures
- **THEN** the reader process loads its models once and reads both pictures

#### Scenario: A read passes the timeout

- **WHEN** a read runs longer than the entry's timeout
- **THEN** the media child stops the reader process and the picture keeps the always-read pass's text
- **AND** the engine label records that the read stopped
- **AND** the next gated picture starts a new reader process

#### Scenario: The reader process returns malformed output

- **WHEN** the reader process's reply is not a list of regions, each with text and a score
- **THEN** the picture keeps the always-read pass's text and the engine label records that the read stopped

### Requirement: The engine label records the second reader's outcome

For a picture that the second reader read, the OCR part of the extraction engine label SHALL be `tesseract+rapidocr-<version>` when its text replaced Tesseract's, with `-kept` appended when Tesseract's text stayed, or `-stopped` when the read stopped. `<version>` SHALL be a token computed at run time from the RapidOCR version, the model SHA-256 values, the entry's values, the enabled scripts and the word floor. Each label SHALL read as image OCR and fit 256 bytes.

#### Scenario: The label names the reader whose text is stored

- **WHEN** the second reader's text replaces a picture's text
- **THEN** the engine label holds `tesseract+rapidocr-<version>`
- **AND** `ocr_text_available` is true

#### Scenario: The label records a read that kept Tesseract's text

- **WHEN** the second reader reads a gated picture and the picture keeps the always-read pass's text
- **THEN** the engine label holds `tesseract+rapidocr-<version>-kept`

#### Scenario: Other values give another token

- **WHEN** the enabled scripts, the word floor or an entry value changes and a gated picture is processed again
- **THEN** its label holds a token that differs from the earlier one

#### Scenario: A release from before this change reads the label

- **WHEN** a release from before this change reads a sidecar whose label names the second reader
- **THEN** it reads the label as image OCR and reads the sidecar's OCR facts without an error

### Requirement: The doctor reports the second reader

When the second-reader setting is set, the doctor SHALL report the enabled scripts and whether the second reader can run. It SHALL warn and name the cause when the second reader cannot run: a missing extra, another RapidOCR version, a missing artifact, a model file whose SHA-256 differs, an always-read list that does not apply, or a Cloud cell. It SHALL warn for each named script that the entry does not ship.

#### Scenario: The second reader is ready

- **WHEN** the setting is `on`, and the extra, the models and the always-read list are in place
- **THEN** the doctor passes and names the scripts that the entry ships

#### Scenario: The extra is missing

- **WHEN** the setting is `on` and the `ocr-second-reader` extra is not installed
- **THEN** the doctor warns that the second reader does not run and names the extra to install

#### Scenario: The always-read list does not apply

- **WHEN** the setting is `on` and the always-read list is unset
- **THEN** the doctor warns that the second reader does not run and names the always-read setting
