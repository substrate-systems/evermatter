## ADDED Requirements

### Requirement: A promoted entry behaves like a shipped one

A vault entry SHALL be validated, offered, ranked and recalled through the same code as a shipped pack entry of the same registry.
Only the fields that the registry schema marks as pack-only SHALL differ.
A vault entry with a parent SHALL inherit the parent's data that this change moves into registries.

#### Scenario: A promoted child type behaves like its parent

- **WHEN** an agent promotes the entity type `design_decision` with parent `decision`, and creates a `design_decision` entity with a project and a decision status
- **THEN** the page validates the decision status, names the project in its log entry and keeps its conclusion under `## Decision`, as a `decision` page does

### Requirement: Entity-type behaviour is registry data

Behaviour that differs by entity type SHALL read the entity-type registry's `claim_sections`, `optional_frontmatter` and traits.
An `optional_frontmatter` field MAY name its allowed values, and a write SHALL refuse any other value with an error that names them.
Code SHALL NOT compare an entity-type key or family to a literal.
`person` SHALL be a closed entity-type trait that code implements.

#### Scenario: A vault type declares its own status field

- **WHEN** a vault promotes the entity type `hypothesis` with the optional field `test_status` allowing `open` and `tested`, and a write sets `test_status: maybe`
- **THEN** the write is refused with an error that names `open` and `tested`

### Requirement: Semantic kinds and labels are promoted like other entries

Semantic kinds, verdicts, belief levels, modalities, inference modes and dimensions SHALL save through the shared registry contract as hash-guarded deltas with a reason.
A saved addition SHALL take effect without a code release, keep history, write a promotion record and revert in one call.
A release SHALL read saved kind and label sections before any release writes them.

#### Scenario: An agent adds a kind to an existing registry

- **WHEN** the vault's semantic-language registry file exists and an agent saves the new kind `protocol`
- **THEN** the save commits, a page with `## Protocol` parses as a rich unit of kind `protocol`, and the next session sees one promotion

### Requirement: A kind cannot take a reserved heading

Validation SHALL refuse a kind or alias that matches a reserved heading, and SHALL name the heading.
The reserved heading SHALL be the relation-section heading that the markdown-relations grammar declares, because the relation parser consumes that section structurally.

#### Scenario: A kind cannot capture the relations section

- **WHEN** an agent saves a kind with the alias `relations`
- **THEN** validation refuses it, names the heading `Relations`, and the registry is unchanged

### Requirement: A deprecated kind captures no heading

A heading that matches only a kind deprecated with no replacement SHALL parse as plain Markdown.
A kind deprecated with a replacement SHALL keep parsing as today.

#### Scenario: Reverting a used kind releases its headings

- **WHEN** the owner reverts the promoted kind `protocol`, which has no parent and two pages use
- **THEN** the kind is deprecated with no replacement, both pages keep their bytes, and their `## Protocol` sections are plain Markdown at the next parse

### Requirement: A promoted relation may declare behaviours

A vault relation SHALL be able to declare behaviours from the closed set that code implements, in addition to those it inherits.
A vault relation deprecated with no replacement SHALL keep its inherited behaviours and SHALL drop the behaviours it declared itself.
A vault relation deprecated with a replacement SHALL keep all its behaviours.

#### Scenario: A vault marks its own relation as weak

- **WHEN** an agent promotes the relation `heard_of` with the behaviour `fallback`
- **THEN** `heard_of` ranks last on the menu and a write that adds it needs a reviewed preview, as `knows` does

#### Scenario: Reverting a relation removes the behaviour it declared

- **WHEN** the owner reverts the promoted relation `overrules`, which declared `replaces` and which two edges use
- **THEN** `overrules` is deprecated with no replacement, the two edges stay readable, and neither edge hides the page it names as superseded

### Requirement: A self-registering writer skips a deprecated key

A writer that registers keys on its own SHALL record each promotion after its write commits.
When it meets a deprecated key, it SHALL select the key's replacement, or write the value as unregistered when the key has none.

#### Scenario: A deprecated document form is not reused

- **WHEN** a capture names a document form that the vault deprecated with no replacement
- **THEN** the source carries the value as unregistered, a finding reports it, and the registry is unchanged

### Requirement: New vault entries are taught

Bootstrap's list of recently added keys SHALL carry each key's description, cut to one line of at most 120 characters, for registries whose entries have a description.
The list SHALL keep its per-registry bound, and the vocabulary section SHALL keep its byte bound.
A vault entry SHALL NOT set `teach`.

#### Scenario: A promoted relation is taught in the next session

- **WHEN** an agent promotes the relation `mentors` with a description, and another session calls bootstrap within 14 days
- **THEN** the vocabulary section lists `mentors` as new, with its description

### Requirement: Domain ties live in one registry

The overlay-only registry `vocabulary-topics` SHALL tie entries of other registries to registered domains.
Each entry SHALL name a registry, a key and its `topics`, and SHALL have inspect, save, history, restore and a promotion record.
A tie SHALL NOT change the content hash of the tied registry.
A topic that names no registered domain SHALL produce a finding and SHALL NOT refuse the save.

#### Scenario: Retagging does not re-parse pages

- **WHEN** an agent ties the kind `protocol` to `health`
- **THEN** the semantic-language registry hash is unchanged and no page is re-parsed

### Requirement: A tie follows its entry

A tie to a key that its registry no longer holds SHALL produce a finding and SHALL be ignored.
A tie SHALL be served only to a caller who can admit the tied entry.
A tie SHALL NOT count as usage of its entry.

#### Scenario: A tie does not disclose a private key

- **WHEN** a restricted caller who cannot admit a private relation inspects the register of a domain that relation is tied to
- **THEN** the register omits the relation and is identical to one with no such tie

### Requirement: A tie is soft and inherited

An entry with no tie SHALL be global.
A domain SHALL inherit the ties of its ancestor domains.
A tie SHALL NOT make the tied entry invalid on any page.

#### Scenario: A domain inherits its parent's register

- **WHEN** the relation `prescribes` is tied to `health`, and the domain `dentistry` declares the parent `health`
- **THEN** `schema.inspect` of `vocabulary-topics` for `dentistry` lists `prescribes`, marked as inherited

#### Scenario: A tied relation stays valid outside its domain

- **WHEN** a page with no health domain writes a `prescribes` relation
- **THEN** the write commits

### Requirement: The relation menu ranks a domain's relations first

The relation menu SHALL sort a relation tied to the subject page's domains, or their ancestors, after tier and before usage.
The page's domains SHALL be its own `topics` and the domains that its project keys map to through the topic carriers, with their ancestors. Folder, tag and home carriers and membership relations SHALL NOT count.
Ranking SHALL read in-memory registry snapshots and SHALL add no query.

#### Scenario: A dentistry page sees health relations first

- **WHEN** an agent writes a relation from a page with `topics: [dentistry]`, and `prescribes` and `treats` share a tier while `treats` has more usage and no tie
- **THEN** the menu lists `prescribes` before `treats`
