## REMOVED Requirements

### Requirement: Each promotion reverts in one call

**Reason**: Split into one requirement per behaviour, and the registry revert now reaches every registry.
**Migration**: The requirements added below carry every rule and scenario of this requirement except the refusal of `remove` in a registry without a usage check, because such a registry now reverts by deprecation.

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

The `remove` verb SHALL be allowed in every registry.
In a registry with a usage check, the server SHALL remove the key when it is vault-added and nothing uses it, and otherwise SHALL deprecate it and list the dependants.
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

### Requirement: A registry without a usage check reverts by deprecation

In a registry with no usage check, a revert SHALL deprecate the key, always, without counting usage, and SHALL list no dependants.
Semantic kinds and the label registries (verdicts, belief levels, modalities, inference modes and dimensions) SHALL follow this rule.

#### Scenario: A document form reverts without a count

- **WHEN** the user asks to undo the promoted document form `field-log`
- **THEN** the one save deprecates `field-log`, reads no usage, lists no dependants, and the registry history records the revert

### Requirement: A deprecated sensitivity class stays where it is carried

A deprecated sensitivity class SHALL keep applying to every page and Records row that carries it, a replacement of that page included, so a revert never strips a label.
A write MAY keep a deprecated class that its page or row already carries, and SHALL refuse to add one.

#### Scenario: A reverted sensitivity class keeps its label on a replacement

- **WHEN** the user reverts the promoted sensitivity class `legal-hold`, and a page that carries it is then replaced
- **THEN** the class is deprecated, and both the old page and its replacement still carry `legal-hold`

#### Scenario: A Records row keeps a reverted class through its next write

- **WHEN** the user reverts the promoted sensitivity class `legal-hold`, and the next write to a Records row that carries it changes another field
- **THEN** the write commits and the row still carries `legal-hold`
- **AND** a write that adds `legal-hold` to a row without it is refused

### Requirement: A deprecation names the replacement its registry needs

A deprecation that a revert produces SHALL name the parent as replacement for an entry with a parent, and the first shipped status of the same `class` for a status.
A deprecation that a revert produces for a vault relation, kind or category with no parent SHALL carry no replacement, and pages and edges that use the entry SHALL stay readable.
Every other deprecation SHALL keep its registry's rule; for a relation, kind or category that is an active replacement, with rename chains allowed.

#### Scenario: A used status reverts to its class's shipped status

- **WHEN** the user asks to undo the promoted status `parked` of class `pending`, which pages carry
- **THEN** the one save deprecates `parked` with the shipped `draft` status as its replacement, without counting the pages, and the pages keep their bytes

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
