## ADDED Requirements

### Requirement: One receipt covers an opened file

On the saved-file page, one opened file version SHALL be one disclosure boundary. Its `release_authorized` receipt SHALL be written before the first byte leaves. It SHALL cover the later requests of the same pass, or of the same browser session for 4 hours. Each later request SHALL still decide release, and SHALL write no second receipt.

#### Scenario: Seeking in a governed recording

- **WHEN** a person opens a governed recording and seeks ten times
- **THEN** the log holds one receipt for that opening, and each seek was decided again
