## ADDED Requirements

### Requirement: Content that ends like tags or a context saves as the parser reads it

When the compact line of an observation parses with tags or a context that its content ends with, `observe_memory` SHALL accept the parser's content, tags and context instead of refusing with `AMBIGUOUS_SEMANTIC_UNIT_CONTENT`, if kind, category, anchor and relations match and the parse re-renders to the line that the arguments render. The reply SHALL name the fields read. A line that saved before SHALL stay byte-identical. The system SHALL NOT move text that the caller did not write.

#### Scenario: Trailing tags in content are read as tags

- **WHEN** an agent adds an observation whose content is "Fixed in #3671 and #3673" with no tags
- **THEN** the observation saves as written, with the content "Fixed in #3671 and" and the tag `3673`
- **AND** the reply names the tag `3673` as read from the text

#### Scenario: A line that saved before is unchanged

- **WHEN** the content is "Costs 12 EUR (incl. VAT)" with the tag `price`
- **THEN** the saved line is the line that the same call saved before this requirement

#### Scenario: A parse that differs in other fields still refuses

- **WHEN** the parse of the line differs from the arguments in its category, its anchor or its relations
- **THEN** the call refuses with `AMBIGUOUS_SEMANTIC_UNIT_CONTENT`

### Requirement: A stale prepared slot on a live page is replaced

For a live page whose lifecycle slot matches neither its bytes nor either slot side, the next lifecycle transition SHALL replace the slot under the prepared guard. An edit, observation, relation decision, or lifecycle-carrying move SHALL each do so. A curation proposal or link repoint SHALL refuse until reconcile. A binding trash proof SHALL count the slot as committed; a non-binding one SHALL refuse as mismatch. A page in the trash with no trash proof SHALL keep the stale refusal.

#### Scenario: An edit replaces a stale slot

- **WHEN** a live page's prepared slot matches neither its current hash nor its own sides
- **THEN** the next edit of the page commits and the slot holds that edit's transition
- **AND** the log holds one warning that names the page and the slot

#### Scenario: A move replaces a stale slot it carries forward

- **WHEN** a live page's prepared slot matches neither its current hash nor its own sides
- **AND** a move carries that page's lifecycle forward
- **THEN** the move commits and the slot holds the move's transition

#### Scenario: A relocation proposal still refuses a stale slot

- **WHEN** a curation proposal or a link repoint writes a live page with a stale slot
- **THEN** it refuses before writing and asks for reconcile

#### Scenario: A binding trash proof commits the stale slot

- **WHEN** a valid trash proof binds the stale slot's after side
- **THEN** the proof counts the slot as committed
- **AND** the transition goes ahead

#### Scenario: A non-binding trash proof refuses as mismatch

- **WHEN** a valid trash proof does not bind the stale slot
- **THEN** the transition refuses with `LIFECYCLE_TRANSITION_MISMATCH`
- **AND** the slot stays

#### Scenario: A page in the trash keeps the stale refusal

- **WHEN** the page is in the trash and its slot matches neither side
- **THEN** the transition refuses with `LIFECYCLE_TRANSITION_STALE`
- **AND** the slot stays
