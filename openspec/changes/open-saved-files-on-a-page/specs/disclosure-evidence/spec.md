## ADDED Requirements

### Requirement: One receipt covers an opened file

Each time the saved-file page opens a file, that opening SHALL be one boundary. It SHALL write the receipt that a download of the file writes, before the first byte leaves. The byte requests of that opening SHALL still check release, and SHALL write no receipt of their own.

#### Scenario: Seeking in a recording under a rule by path

- **WHEN** a person opens a recording that a rule by path releases, and seeks ten times
- **THEN** the log holds one receipt for that opening, and each seek was checked again
