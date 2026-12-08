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

When a page's prepared lifecycle slot matches neither the page's current bytes nor its own before or after side, and no trash proof binds it, the next edit or observation lifecycle transition on that live page SHALL replace the slot under the prepared guard and log one line that names the page and the slot. It SHALL NOT refuse every edit with `LIFECYCLE_TRANSITION_STALE`. A relocation of a live page with such a slot SHALL still refuse it with `LIFECYCLE_TRANSITION_STALE` and ask for reconcile. A slot with a trash proof, and any slot of a page in the trash, SHALL keep its refusal.

#### Scenario: An edit replaces a stale slot

- **WHEN** a live page's prepared slot matches neither its current hash nor its own sides
- **THEN** the next edit of the page commits and the slot holds that edit's transition
- **AND** the log holds one warning that names the page and the slot

#### Scenario: A trash proof keeps the refusal

- **WHEN** the stale slot's transition has a trash proof, or its page is in the trash
- **THEN** the transition refuses and the slot stays
