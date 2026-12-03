## ADDED Requirements

### Requirement: New image extraction uses OCR without legacy annotations

An upgraded worker SHALL use the supported image decoder and apply the existing OCR confidence contract in newly computed image extractions. The legacy caption and zero-shot image tag settings SHALL have no effect on these extractions.

#### Scenario: An upgraded worker computes an image extraction

- **WHEN** a picture enters processing under an upgraded worker
- **THEN** the worker keeps the OCR text allowed by the confidence policy
- **AND** neither retired producer adds text
- **AND** an imported description remains in the source description section

#### Scenario: An older worker computed a result before upgrade

- **WHEN** the upgraded worker publishes a pending image extraction computed before upgrade
- **THEN** publication accepts the existing extraction identifier and text
- **AND** the stored extraction remains available to search under the ordinary rules

## MODIFIED Requirements

### Requirement: Image Sidecars Report Retained OCR Text Availability

After image OCR completes, the page read SHALL derive `ocr_text_available` from the released extraction provenance. It SHALL be true when the OCR step retained a non-whitespace character, and false when the OCR step retained none. The page read SHALL omit the field when availability is unknown. The raw content and content hash SHALL still describe the stored page.

#### Scenario: An image supplies OCR text

- **WHEN** image OCR retains text
- **THEN** the sidecar page read reports `ocr_text_available: true`

#### Scenario: Tags or a caption are the only extracted text

- **WHEN** an earlier worker computed an extraction with captions or tags and recorded that OCR retained no text
- **THEN** the sidecar page read reports `ocr_text_available: false` and `processing_state: completed`
- **AND** the stored caption or tags stay searchable and any withheld OCR words stay out of search

#### Scenario: OCR text availability is unknown

- **WHEN** a sidecar or pending extraction result predates the measurement, or the measurement would exceed the engine label's byte limit
- **THEN** the page read omits `ocr_text_available`

#### Scenario: Reprocessing supersedes an extraction

- **WHEN** reprocessing replaces a completed image extraction
- **THEN** the earlier extraction keeps its recorded `ocr_text_available` on the prior extraction page
- **AND** the current sidecar reports only the new extraction's availability, omitting the field if the new result does not measure it
