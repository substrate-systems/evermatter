## MODIFIED Requirements

### Requirement: A corrected Source preserves the previous original

`capture_source` SHALL accept a correction naming one predecessor, its historical page hash and a reason.
It SHALL create one successor and an immutable correction receipt atomically, without rewriting predecessor bytes.
The predecessor SHALL have an existing canonical identity and satisfy current point authority.
A stale hash or an existing successor SHALL refuse the correction without an orphan capture.
No writer but statement removal SHALL later take words from the predecessor or the receipt.

#### Scenario: A corrected original replaces a retyped capture

- **WHEN** a caller captures a corrected original with the predecessor's current historical hash
- **THEN** the old Source and its original remain byte-identical
- **AND** the successor and receipt explicitly identify the correction
- **AND** two concurrent corrections of that predecessor cannot both commit

#### Scenario: A statement is removed from a replaced text

- **WHEN** a forgotten sentence stands in a replaced Source that was saved by typing and in the receipt's reason
- **THEN** the sentence is cut from the replaced page
- **AND** the receipt's reason reads "removed on request"
- **AND** the successor and the receipt still identify the correction

### Requirement: The receipt alone decides that a Source is replaced

The existence of a correction receipt, named after the memory id of the Source it replaces, SHALL decide. A receipt whose content cannot be read SHALL still silence its Source.
The replaced Source, its original and the receipt SHALL stay byte-identical unless statement removal changes them. An exact unit read or a read with `follow_corrections=false` SHALL still return the replaced page.
A replaced Source SHALL count as no live Source for payload or URL reuse.

#### Scenario: A receipt is damaged

- **WHEN** a receipt's file is empty or is not valid JSON
- **THEN** no reply names or quotes the Source that its file name identifies

#### Scenario: The same text is saved again

- **WHEN** a caller saves text that only a replaced Source holds
- **THEN** the save writes a new Source and reports no reuse

#### Scenario: A removal cleans a replaced Source

- **WHEN** statement removal cuts words from a replaced Source and from its receipt's reason
- **THEN** the receipt still names the same successor and the Source stays replaced
- **AND** a read with `follow_corrections=false` returns the page without the words

### Requirement: A metadata-only correction reuses the predecessor's original

`capture_source` SHALL accept a correction without `files`, `content` or `passages` when the predecessor has a stored original.
It SHALL read that original and refuse with `SOURCE_ORIGINAL_CHANGED` when its SHA-256 differs from the predecessor's recorded hash.
It SHALL store those bytes as the successor's original under the predecessor's original filename and content type.
The successor SHALL take its title from the call.
It SHALL take its URL, kind, domain, projects, tags, document form and reason for capture from the call when the call sets them, and from the predecessor when the call omits them.
It SHALL take its compiled-note backlinks from the predecessor.
The successor SHALL receive its own identity check.
The successor's original SHALL be queued for media processing when it is committed, as every binary Source capture SHALL be, so its page receives the document's text without waiting for a file-watcher event.
A correction SHALL NOT be answered with an earlier Source that holds the same bytes.
The correction SHALL leave the predecessor page and its original byte-identical, and every existing correction guard SHALL apply. Statement removal, as the `statement-removal` capability defines it, MAY later cut words from the predecessor page or remove both whole.

#### Scenario: A wrong DOI is corrected without a re-upload

- **WHEN** an agent corrects a binary Source with the predecessor's current page hash, a reason and the document's own DOI, and sends no file
- **THEN** one successor and one receipt are written
- **AND** the successor's original has the predecessor's SHA-256 and the successor lists the predecessor's backlinks
- **AND** the predecessor page and original are unchanged

#### Scenario: A corrected Source is processed

- **WHEN** a metadata-only correction of a PDF Source commits
- **THEN** the successor's page records `processing_state: pending` and a media job exists for its original

#### Scenario: A correction that names only what was wrong keeps the rest

- **WHEN** an agent corrects a binary Source with no file, the same title, a new URL, new tags and the correction, and omits every other field
- **THEN** the successor has the new URL and tags
- **AND** the successor keeps the predecessor's kind, domain, projects, document form and reason for capture

#### Scenario: The stored original no longer matches

- **WHEN** the predecessor's original differs from its recorded SHA-256
- **THEN** the correction refuses with `SOURCE_ORIGINAL_CHANGED` and writes nothing

#### Scenario: A correction is undone

- **WHEN** an agent corrects the successor back to the predecessor's metadata
- **THEN** a second successor and receipt are written, and every earlier page and receipt remains
