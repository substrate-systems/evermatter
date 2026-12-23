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
