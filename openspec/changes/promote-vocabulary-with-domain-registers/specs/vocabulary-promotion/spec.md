## ADDED Requirements

### Requirement: A promoted entry is first class

A vault entry SHALL be read, ranked, validated, offered, taught and recalled through the same path as a shipped pack entry of the same registry.
Only the fields that the registry schema marks as pack-only SHALL differ: `behaviours`, `generic`, `frontmatter_fields`, `teach` and the page-field pointer role.
A vault entry SHALL inherit behaviours from its parent and SHALL NOT set them.
Bootstrap SHALL teach a vault entry from its `description`.

#### Scenario: A promoted relation is taught

- **WHEN** an agent promotes the relation `mentors` with a description, and a later session calls bootstrap
- **THEN** bootstrap teaches `mentors` from that description, as it teaches a pack relation from its `teach` line

#### Scenario: A promoted child type behaves like its parent

- **WHEN** an agent promotes the entity type `design_decision` with parent `decision`
- **THEN** every writer and reader that treats a `decision` page specially treats a `design_decision` page the same way

### Requirement: Entity-type behaviour follows declared traits

Code SHALL NOT branch on an entity-type key or family.
Behaviour that differs by entity type SHALL read a trait that the entity-type schema declares.
A child type SHALL inherit its parent's traits.

#### Scenario: A trait reaches a promoted child

- **WHEN** a vault promotes `research_question` with parent `question`, and `question` declares a trait
- **THEN** a page of type `research_question` gets the behaviour that trait drives

### Requirement: Semantic kinds and labels are promoted like other entries

Semantic kinds, verdicts, belief levels, modalities, inference modes and dimensions SHALL save through the shared registry contract as hash-guarded deltas with a reason.
A saved addition SHALL take effect without a code release, keep history, write a promotion record and revert in one call.
A release SHALL read saved kind and label sections before any release writes them.

#### Scenario: An agent adds a kind to an existing registry

- **WHEN** the vault's semantic-language registry file exists and an agent saves the new kind `protocol`
- **THEN** the save commits, a page with `## Protocol` parses as a rich unit of kind `protocol`, and the owner's next session sees one promotion

### Requirement: A kind cannot take a reserved heading

Validation SHALL refuse a kind or alias that would match a heading the product reserves, such as `Relations`, and SHALL name the heading.

#### Scenario: A kind cannot capture a reserved heading

- **WHEN** an agent saves a kind with the alias `relations`
- **THEN** validation refuses it, names the reserved heading `Relations`, and the registry is unchanged

### Requirement: Every registry addition is recorded as a promotion

A key that a writer registers on its own SHALL write the same promotion record as a key added through `schema.save`.
A bulk writer SHALL write one record per originating write.

#### Scenario: A self-registered source kind surfaces once

- **WHEN** a capture registers the new source kind `podcast` and the owner's next session calls bootstrap
- **THEN** `recent_promotions` holds one entry for `podcast`, and it reverts in one call

### Requirement: Every promotion reverts in one call on every registry

A registry promotion's revert SHALL remove the key when its usage reads zero.
It SHALL deprecate the key when pages use it or when the registry has no usage check.
The result SHALL say whether the key was removed or deprecated.

#### Scenario: A used status is deprecated, not removed

- **WHEN** the owner reverts the promoted status `parked`, and three pages carry it
- **THEN** the revert deprecates `parked`, the pages keep it, offers drop it, and the result says it was deprecated

#### Scenario: A registry without a usage check still reverts

- **WHEN** the owner reverts a promoted sensitivity class
- **THEN** the revert deprecates it in one call and does not refuse

### Requirement: A registry entry may belong to domains

A registry that lists `topics` among its fields SHALL let an entry carry `topics`: the registered domains it belongs to.
An entry with no topics SHALL be global.
A domain SHALL inherit the entries tied to its ancestor domains.
`topics` SHALL be editable on an existing entry.
A topic that names no registered domain SHALL produce a finding and SHALL NOT refuse the save.
Keys and aliases SHALL stay unique across the vault, whatever their topics.
A tied entry SHALL stay valid on every page.

#### Scenario: A domain inherits its parent's register

- **WHEN** the relation `prescribes` carries `topics: [health]`, and the domain `dentistry` declares the parent `health`
- **THEN** the register of `dentistry` includes `prescribes`, marked as inherited

#### Scenario: A tied entry stays valid outside its domain

- **WHEN** a page with no health topic writes a `prescribes` relation
- **THEN** the write commits; the relation is not ranked first there

### Requirement: Writers rank a domain's entries first

When a page's topics resolve to a domain, the relation menu, entity-type resolution and category offers SHALL rank the entries tied to that domain or its ancestors before global entries of equal standing.
Ranking SHALL read the in-memory registry snapshot and SHALL add no query per entry.
Changing an entry's `topics` SHALL NOT change the relation-registry hash that the graph binds.

#### Scenario: A health page sees health relations first

- **WHEN** an agent writes a relation from a page whose topics resolve to `dentistry`
- **THEN** the menu lists `prescribes` before global relations of equal standing

### Requirement: Inspect returns a domain's register

`schema.inspect` SHALL accept a `topics` filter and return the entries tied to that domain, with inherited entries marked.
Removing a domain SHALL report how many registry entries are tied to it.

#### Scenario: The owner inspects one domain's vocabulary

- **WHEN** an agent calls `schema.inspect` with `topics: [dentistry]`
- **THEN** the result lists the entries tied to `dentistry` and, marked as inherited, those tied to `health`
