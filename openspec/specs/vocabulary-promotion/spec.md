# vocabulary-promotion Specification

## Purpose

How a vault adds its own vocabulary entries (entity types, relations, semantic kinds and labels) so that each one behaves like a shipped entry, and how a domain tie lets agents working in that domain find and reuse the entry instead of promoting a duplicate.

## Requirements

### Requirement: A promoted entry behaves like a shipped one

A vault entry SHALL be validated, offered, ranked and recalled through the same code as a shipped entry of the same registry.
Only three things SHALL differ: pack-only fields; the relation menu, which ranks an extension before a core relation; and a caller denied the overlay, who classifies against the shipped pack.
A vault entity type with a parent SHALL inherit the parent's data that this change moves into registries. A promoted note type inherits as `note-type-registry` states.

#### Scenario: A promoted child type behaves like its parent

- **WHEN** an agent promotes the entity type `design-decision` with parent `decision`, and creates a `design-decision` entity with a project and a decision status
- **THEN** the page validates the decision status, names the project in its log entry and keeps its conclusion under `## Decision`, as a `decision` page does

### Requirement: Entity-type behaviour is registry data

Claim sections, optional frontmatter values and the person family SHALL read the entity-type registry's `claim_sections`, `frontmatter_values` and closed trait `person`, which code implements.
`frontmatter_values` MAY name an `optional_frontmatter` field's allowed values; a write SHALL refuse any other value and name the allowed ones.
For these three, code SHALL NOT compare an entity-type key or family to a literal; referent resolution's type-noun lists stay model-judgement debt.

#### Scenario: A vault type declares its own status field

- **WHEN** a vault promotes the entity type `hypothesis` with the optional field `test_status`, whose `frontmatter_values` allow `open` and `tested`, and a write sets `test_status: maybe`
- **THEN** the write is refused with an error that names `open` and `tested`

### Requirement: Semantic kinds and labels are promoted like other entries

Semantic kinds, verdicts, belief levels, modalities, inference modes and dimensions SHALL save through the shared registry contract as hash-guarded deltas with a reason.
A saved addition SHALL take effect without a code release, keep history, write a promotion record and revert in one call.
A release SHALL read saved kind and label sections before any release writes them.

#### Scenario: An agent adds a kind to an existing registry

- **WHEN** the vault's semantic-language registry file exists and an agent saves the new kind `protocol`
- **THEN** the save commits, a page with `## Protocol` parses as a rich unit of kind `protocol`, and the next session sees one promotion

### Requirement: A kind save previews the headings it takes over

A save that adds a heading spelling (a kind's key, an alias or a language label) SHALL first return a preview.
The preview SHALL name how many existing pages have a heading that the spelling would take over, with up to five example paths.
When that count cannot be read, the preview SHALL say that it is unknown and SHALL NOT report zero.
The save SHALL commit only when `review` holds that preview's `review_token`, as a weak relation does (`name-every-relation`).

#### Scenario: A kind with a claim trait commits only after its preview

- **WHEN** an agent saves the kind `background` with the trait `assertion` without `review`
- **THEN** the save changes nothing and returns a preview that names how many pages have a `## Background` heading, up to five of their paths and a `review_token`
- **AND** the same save with the preview's `review_token` commits

#### Scenario: A language label takes the same preview

- **WHEN** an agent saves the German label `Hintergrund` for an existing kind without `review`
- **THEN** the save changes nothing and returns a preview for the `## Hintergrund` headings

### Requirement: A kind cannot take a reserved heading

Validation SHALL refuse a heading spelling (a kind's key, an alias or a language label) that matches a reserved heading, and SHALL name the heading.
The reserved heading SHALL be the relation-section heading that the markdown-relations grammar declares, because the relation parser consumes that section structurally.

#### Scenario: A kind cannot capture the relations section

- **WHEN** an agent saves a kind with the alias `relations`
- **THEN** validation refuses it, names the heading `Relations`, and the registry is unchanged

#### Scenario: A language label cannot capture the relations section

- **WHEN** an agent saves the vault label `Relations` for an existing kind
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

### Requirement: A promotion names the tie step

When a `save`, `save-relations`, `save-entity-types` or `infer` save of `relations` or `categories` registers a key in a registry other than `vocabulary-topics` and the domain registry, its response SHALL carry `next_action` naming the `vocabulary-topics` save that ties the key to a domain, with the key filled in.
A key that replaces a key deprecated in the same save SHALL NOT be offered, because the new key keeps the old key's ties, or its lack of them.
The receipt lines SHALL be unchanged.

#### Scenario: A promoted relation names its tie

- **WHEN** an agent saves the new relation `x.soothes` through `save-relations`
- **THEN** the response's `next_action` names a `vocabulary-topics` save whose tie attributes carry `registry: relations` and `key: x.soothes`

#### Scenario: A tie save offers no tie

- **WHEN** an agent saves a tie in `vocabulary-topics`
- **THEN** its response carries no tie step

#### Scenario: A rename offers no tie

- **WHEN** an agent saves `x.calms` and deprecates `x.soothes` in favour of `x.calms` in one save
- **THEN** the response carries no tie step

### Requirement: A relation save states the direction it inherited

When a `save` or `save-relations` call registers a new relation whose proposal sets no `direction`, the call SHALL commit and its response SHALL carry a warning.
The warning SHALL name the key, the direction the saved entry carries, and its parent.
The warning SHALL say to set `direction: directed` when one side acts on the other, and that a saved relation keeps its direction, so the owner reverts the save first.
A new relation that inherits `directed` SHALL carry no such warning.

#### Scenario: A relation under the generic parent warns

- **WHEN** an agent saves the new relation `x.prescribes` with the parent `relates_to` and no `direction`
- **THEN** the save commits and the response carries a warning that names `x.prescribes`, `symmetric` and `relates_to`, and says to set `direction: directed` if one side acts on the other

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

### Requirement: The subject page's domains for the relation menu

The relation menu's domain key SHALL read the subject page's own `topics` and the domains that its project keys map to through the topic carriers, with their ancestors.
Folder, tag and home carriers and membership relations SHALL NOT count.
The menu SHALL read these domains and the ties from in-memory registry snapshots and SHALL add no query.
The order of the menu's keys lives in `relation-vocabulary-evolution`.

#### Scenario: A folder carrier does not rank the menu

- **WHEN** a page with no `topics` and no project sits in a folder that a topic carrier maps to `health`, and `prescribes` is tied to `health`
- **THEN** the menu ranks `prescribes` as a relation with no tie
