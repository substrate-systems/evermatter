## REMOVED Requirements

### Requirement: Each promotion reverts in one call

**Reason**: Split into one requirement per behaviour, and the registry revert now reaches every registry.
**Migration**: The requirements added below carry every rule and scenario of this requirement except the refusal of `remove` in a registry without a usage check, because every registry now declares one.

## ADDED Requirements

### Requirement: A promotion reverts in one call on the user's request

Every `recent_promotions` entry SHALL revert through one call keyed by its ref on a tool that is already destructive.
Its item context SHALL name that call and serve a `revert_fingerprint`, computed at read time and separate from the entry's review fingerprint.
Every revert SHALL require that `revert_fingerprint`; a stale value SHALL refuse the call and change nothing.

#### Scenario: A revert needs the current revert fingerprint

- **WHEN** the agent runs an entity revert without a `revert_fingerprint`, or with one read before a later note linked the entity
- **THEN** the call refuses, changes nothing, and the entry's item context lists the later note as a dependant
- **AND** after the user has seen and named that dependant, the same call with the newly read `revert_fingerprint` reverts the entity

#### Scenario: A busy page does not re-raise a dismissed promotion

- **WHEN** the agent dismisses a promotion entry, and later writes edit the promoted entity's page and add inbound links to it
- **THEN** the entry's review fingerprint is unchanged and the entry stays dismissed, while its `revert_fingerprint` changes

#### Scenario: A removal by another route settles the entry

- **WHEN** the promoted edge is removed by an ordinary edit of the page rather than the revert call
- **THEN** the entry settles because the edge is absent

### Requirement: A revert runs only on the user's request

A revert SHALL run only on the user's request, which is its confirmation, and history and logs SHALL keep both the promotion and its revert.

#### Scenario: A revert keeps the promotion in history

- **WHEN** the user asks to undo a promoted relation and the agent runs its revert
- **THEN** the registry history holds both the addition and the revert

### Requirement: An edge or entity reverts through one curation call

A typed edge or an entity creation SHALL revert through `maintain_memory(mode="curation", curation_action="revert", review_ref=<entry ref>, expected_plan_fingerprint=<revert_fingerprint>, why)`.
Its `revert_fingerprint` SHALL be `curation.plan_fingerprint` of the deterministic revert plan, whose binding manifest carries the dependant list and the content hash of each page that the plan changes.
The call SHALL recompute that plan from current state, seal it and apply it in the same call.

#### Scenario: An edge reverts in one call

- **WHEN** the user asks to undo a promoted `owns` edge and the agent runs the entry's revert call
- **THEN** the one call removes the bullet, the page log records the removal, and the entry settles

### Requirement: An edge or entity revert removes only the promotion

For a typed edge, the revert plan SHALL hold one `remove_relation` step.
For an entity creation, its steps SHALL remove the promotion's own edges and then trash the entity.
The item context SHALL list every other inbound link to the entity as a dependant; a link from the promotion's originating write SHALL NOT be one.
No revert SHALL land on `triage_memory` or `connect_memory`.

#### Scenario: An entity reverts in one call

- **WHEN** the user asks to undo a promoted entity that only the promotion's own edges and its originating note link to
- **THEN** one call removes those edges and moves the entity page to the trash, with no separate preview or apply call

### Requirement: A registry addition reverts through one save

A registry addition SHALL revert through one `schema_memory` save of that key with a `remove` delta, `expected_hash=<revert_fingerprint>` and `why`, where the `revert_fingerprint` is the registry's current `expected_hash`.
The save SHALL take no `vocabulary_ref` or `vocabulary_fingerprint`.
A revert SHALL NOT restore an older registry version or drop a later save.

#### Scenario: A registry revert keeps a later save

- **WHEN** the user reverts a promoted relation after a later save added another relation
- **THEN** only the reverted key changes, and the later relation stays

### Requirement: A registry revert removes or deprecates from current usage

Every registry SHALL declare a usage check that reads an index or projection, so the `remove` verb SHALL be allowed in every registry.
The server SHALL remove the key when it is vault-added and nothing uses it, and otherwise SHALL deprecate it and list the dependants.
Unavailable usage SHALL refuse removal.

#### Scenario: A used type is deprecated, not removed

- **WHEN** the user asks to undo a promoted entity type that two entities use
- **THEN** the one `schema_memory` save deprecates the type, lists the two entities as dependants, and leaves every later registry save in place

#### Scenario: An unused type is removed

- **WHEN** the user asks to undo a promoted entity type that nothing uses
- **THEN** the one call removes the key and the registry history records the removal

#### Scenario: Unavailable usage refuses removal

- **WHEN** a revert runs while a registry's usage count cannot be read
- **THEN** the save is refused and the registry is unchanged

### Requirement: A deprecation names the replacement its registry needs

A deprecated entry with a parent SHALL name its parent as replacement.
A deprecated status SHALL name the first shipped status of the same `class`.
A deprecated vault relation, kind or category with no parent SHALL carry no replacement, and pages and edges that use it SHALL stay readable.

#### Scenario: A used status reverts to its class's shipped status

- **WHEN** the user asks to undo the promoted status `parked` of class `pending`, and three pages carry it
- **THEN** the one save deprecates `parked` with the shipped `draft` status as its replacement and lists the three pages as dependants

#### Scenario: A used category reverts

- **WHEN** the user asks to undo the promoted category `field-note`, which four observations use
- **THEN** the one save deprecates `field-note` with no replacement, and the four observations keep their category

#### Scenario: A used root relation reverts

- **WHEN** the user asks to undo the promoted relation `mentors`, which has no parent and two edges use
- **THEN** the one save deprecates `mentors` with no replacement, the two edges stay readable, and the menu stops offering it

### Requirement: Domain removal counts every reference

Domain removal SHALL count page `domain` and `topics` fields, home topic selectors, vocabulary ties and replacement references.
Scalar-domain display counts alone SHALL NOT establish that a domain is unused.

#### Scenario: A tied domain is not removed silently

- **WHEN** the user reverts a promoted domain that one relation is tied to
- **THEN** the domain is deprecated and the tie is listed as a dependant
