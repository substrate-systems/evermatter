## ADDED Requirements

### Requirement: A file that was stored already names what its page does not hold

The result row of a Source or Evidence file that was stored already SHALL name each text and each field of the call that the file's page does not hold: a `transcription` as `not_recorded`, and a field with another value in `fields_not_applied`, with both values. A text or value that the page holds SHALL NOT count as unrecorded. The reply SHALL say once what was not saved and how to keep it.

#### Scenario: A stored file is saved again with a text and another reason

- **WHEN** an agent saves a stored file again as a Source with a transcription and another reason
- **THEN** its row reports `transcription` as `not_recorded` and names the reason in `fields_not_applied`
- **AND** the reply says to put what was not saved in a note that cites that page
- **AND** the page is unchanged

### Requirement: The row of a stored file leaves out what is not compared

The row of a file that was stored already SHALL NOT name a setting that no page keeps, such as speaker labels. A page that the caller may not read in full SHALL NOT be compared, and the row SHALL say nothing about it.

#### Scenario: The page of a stored file is owner-only

- **WHEN** a caller hands over a stored file again with another reason, and may not read the file's page in full
- **THEN** the row names no text and no field, and does not say that the page was not compared

### Requirement: A hand-over records the text of the file that it selects

A new hand-over of a Source file with an `adoption` SHALL record the transcription of the selected file on its page. A malformed transcription SHALL refuse the call before anything is stored. A transcription of a file that the adoption did not select SHALL be reported as `not_recorded` on that file's row, and the reply SHALL say to hand that file over with its text.

#### Scenario: A hand-over of two files with a text for each

- **WHEN** an agent hands over two files, each with a transcription, and selects one
- **THEN** the selected file is stored with its text
- **AND** the row of the other file reports its transcription as `not_recorded`

#### Scenario: A malformed transcription

- **WHEN** a hand-over sends a transcription that names no supplied file
- **THEN** the call is refused and nothing is stored

## MODIFIED Requirements

### Requirement: File evidence carries a caption and a citation

`save_evidence` SHALL accept `description` together with `files`. The one caption SHALL apply to every file in the call and SHALL be written on each newly stored original's page. A file that was already stored SHALL keep its page unchanged and SHALL report `caption` as `not_recorded`, unless that page holds the same caption. Each kept file's result row SHALL carry `cite`, a wikilink to the file's page.

#### Scenario: A caption lands with the original

- **WHEN** an agent calls `save_evidence` with one file and a `description`
- **THEN** the original's page holds the description
- **AND** the result row reports `caption` as `recorded` and carries `cite`

#### Scenario: An observation cites the kept file

- **WHEN** an agent writes an observation whose text includes the row's `cite`
- **THEN** the original's page lists that note among its inbound links

#### Scenario: A caption has no page to land on

- **WHEN** a `save_evidence` call with `description` also carries an adoption or `archive="members"`
- **THEN** the call is refused before anything is stored

#### Scenario: The caption of a file that was stored already

- **WHEN** an agent saves a stored file again with a `description`
- **THEN** the result row reports `caption` as `recorded` where the page holds the same caption, and as `not_recorded` otherwise
- **AND** the page is unchanged
