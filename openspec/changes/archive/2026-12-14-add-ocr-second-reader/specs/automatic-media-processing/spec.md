## MODIFIED Requirements

### Requirement: Image OCR Keeps Only Confident Words Searchable

Image OCR, including OCR of video scene frames, SHALL keep in `## Extracted text` only the words whose Tesseract confidence is at or above a configured floor, with the spacing of Tesseract's own text output. When the second OCR reader replaces a picture's text, `## Extracted text` SHALL hold the second reader's confident text instead. The default floor SHALL be 70 on Tesseract's 0-100 scale, and a floor of 0 SHALL keep every Tesseract word searchable. PDF page OCR SHALL be unchanged.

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

## ADDED Requirements

### Requirement: Withheld OCR Words Stay Out Of Search

Tesseract words under the floor SHALL be kept in a `## Low-confidence OCR` section of the same sidecar, behind a marker comment that proves the section is the sidecar's own and not OCR text. When the second OCR reader replaces a picture's text, that section SHALL hold all of Tesseract's text. Every search field SHALL omit that section, and so SHALL any page the sidecar's text is carried into, including the preserved notes of a re-rendered sidecar.

#### Scenario: Tesseract's text leaves search when the second reader replaces it

- **WHEN** the second reader replaces a picture's text and Tesseract kept a word at or above the floor
- **THEN** that word is in `## Low-confidence OCR`
- **AND** a search for a word that Tesseract read and the second reader's confident text lacks does not match the sidecar

### Requirement: Image Sidecars Record The Tesseract OCR Confidence

The sidecar SHALL record the mean word confidence of the chosen Tesseract pass as `ocr_confidence`, also when the second OCR reader replaced the picture's text. A sidecar without `ocr_confidence` SHALL stay searchable as before.

#### Scenario: A replaced picture keeps Tesseract's confidence

- **WHEN** the second reader replaces a picture's text
- **THEN** `ocr_confidence` is the mean word confidence of the always-read pass
