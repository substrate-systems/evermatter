## ADDED Requirements

### Requirement: The owner can audit links in stored rows

The owner-only `maintenance.audit` operation SHALL accept the opt-in category `row_link_reach`. It SHALL check declared references and link fields in stored collections using normal read resolution, without parsing the page corpus. It SHALL exclude undeclared text, child table columns, Planning parent and area, and file and derived collection rows. The reply SHALL distinguish a completed check with no failures from incomplete coverage.

#### Scenario: Declared fields hold links with different outcomes

- **WHEN** a collection has a missing referenced row, a missing page, a resolvable title, a live row link or an external link
- **THEN** the audit reports one finding per field with confirmed failures, with its collection title, filled row count, confirmed failure count and up to 20 openable row references with their failing values
- **AND** it reports external links and titles that need an unavailable page index as unchecked
- **AND** it reports a withheld target collection or key as unavailable

#### Scenario: A collection cannot finish

- **WHEN** a read is busy, exceeds its budget or cannot check a field
- **THEN** the audit keeps the completed fields and lists the unchecked fields or collections with a reason and no counts for those checks
- **AND** it retries each busy collection once after the first pass, within the request deadline

#### Scenario: Every eligible link reaches its target

- **WHEN** all eligible fields were checked and every link reaches its target
- **THEN** the audit reports zero failures and says that the check found no broken links
