## ADDED Requirements

### Requirement: The owner can audit links in stored rows

The owner-only `maintenance.audit` operation SHALL accept the opt-in category `row_link_reach`. It SHALL check declared references and link fields in the stored collections that the caller can read, using normal read resolution, including nested fields and child tables. It SHALL run without parsing the page corpus when no selected category requires it. A declared link field asserts that a target exists. A link in page prose can be a forward reference under the attention queue's wikilink rules.

#### Scenario: Normal resolution confirms a failure

- **WHEN** a declared reference or link names no target in a normal read
- **THEN** the audit reports one finding per field with confirmed failures, with its collection title, filled row count, failure count and up to 20 openable row references with bounded examples of their failing values
- **AND** a withheld row or page counts the same as a missing row or page
- **AND** an existing file or retired item path that normal resolution accepts counts as reached
- **AND** a column that only the display declares as a link is checked like a declared link

#### Scenario: Coverage is incomplete

- **WHEN** a field or collection could not be checked
- **THEN** the first sentence states that the check is incomplete
- **AND** each gap is listed with its reason, including an unreadable source, an unavailable target, an unready page index, several pages matching a title, a target list kept in files or a list whose schema changed during the check
- **AND** missing and withheld target collections read alike, with a separate row count and up to 20 of the caller's rows and values
- **AND** the first sentence counts those rows apart from links that lead nowhere
- **AND** a declared reference that no row fills is no gap, whatever became of its target
- **AND** a target list that cannot be read does not hide confirmed failures to other lists in the same field
- **AND** a title that several pages share has its own reason, row count and up to 20 of the caller's rows and values

#### Scenario: A collection cannot finish

- **WHEN** a read is busy, exceeds its budget or cannot check a field
- **THEN** the audit keeps the completed fields and lists the unchecked fields or collections with a reason
- **AND** a field that is too large does not stop the next field
- **AND** timeout, cancellation or busy stops the collection, and a timeout names the stage in the budget block
- **AND** the audit retries each busy collection once after the first pass, within the request deadline

#### Scenario: Some fields or values are outside the check

- **WHEN** the audit encounters external links, Planning parent or area, text with no declared target, or references or links in file or derived collections
- **THEN** the reply names the exclusions separately from unchecked fields and collections
- **AND** it names a file collection only to a caller who may see it
- **AND** a link is external when its field declares a kind outside the vault, or when its value starts with a URI scheme that the vault does not own and continues directly after the colon, even when white space follows later; a title with a space after its colon is checked as a title
- **AND** these exclusions do not make coverage incomplete

#### Scenario: Every eligible link reaches its target

- **WHEN** all eligible fields were checked and every in-scope link reaches its target
- **THEN** the audit reports zero failures and says that the check found no broken links

## MODIFIED Requirements

### Requirement: Budgeted Audit Coverage Is Explicit

Deadline-limited audits SHALL mark incomplete coverage in the coverage carrier and name skipped or truncated stages in the budget block. Unknown counts SHALL stay unknown. Complete reports SHALL keep their findings and presentation. Each row link field SHALL be one check. Findings SHALL have complete prerequisites. They SHALL come from completed checks or row link failures proved by normal resolution.

#### Scenario: Parsing stops before the corpus is complete
- **WHEN** the audit reads only a prefix of the eligible corpus before its allowance expires
- **THEN** coverage states that the corpus is incomplete
- **AND** no corpus-dependent orphan, absence or link census is reported from that prefix

#### Scenario: Completed findings remain actionable
- **WHEN** a report retains several completed checks and skips later checks
- **THEN** the existing action-first order applies to the completed findings
- **AND** the response does not claim a complete audit of the vault

#### Scenario: The full-detail request runs out of time
- **WHEN** a caller requests full detail and the request allowance expires
- **THEN** full detail does not extend the request deadline
- **AND** the response reports its incomplete coverage or the final release budget error

#### Scenario: An interrupted semantic check leaves no metadata
- **WHEN** a requested semantic check is interrupted before producing its metadata
- **THEN** actionable and full presentation both report its upstream findings as incomplete
- **AND** observation and legacy-backlog completion fields cannot imply that the missing work finished
