## ADDED Requirements

### Requirement: A status may mark an item as waiting on someone else
A Planning status entry MAY declare the boolean attribute `awaits`. Code SHALL branch on `awaits` as it branches
on `class`, and never on a status value. The shipped pack SHALL include `status.waiting` with class `open` and
`awaits: true`. A vault MAY declare `awaits` on its own statuses.

#### Scenario: A vault status that awaits
- **WHEN** the owner saves `status.pending-approval` with class `open` and `awaits: true`
- **THEN** open items in that status reach the agenda's waiting list

### Requirement: A pack that grows does not lock out a vault
When the vault overlay defines a key that the shipped pack also defines, the overlay SHALL still load. A vault
entry with the shipped class and parents that sets no other attribute differently is redundant, and the shipped
entry applies with its `awaits`. Any other vault entry keeps its own meaning in that vault, so no stored item
changes class. Each case SHALL be a warning finding, and no finding SHALL make the overlay unavailable.

#### Scenario: A vault already defined waiting
- **WHEN** a vault overlay saved `status.waiting` with class `open` before the pack shipped it
- **THEN** the overlay's other values still load, `waiting` takes the shipped entry with `awaits`, and a finding
  names the duplicate

#### Scenario: A vault entry equal to the shipped one
- **WHEN** a vault overlay repeats `status.waiting` exactly as the pack ships it
- **THEN** the shipped entry applies, and a finding says the vault entry is redundant

### Requirement: A Planning write adds Planning's window fields
A Planning write that sets `window_start` or `window_end` on a plan whose schema lacks either SHALL add both
fields, with their fixed Planning definitions, and the reply SHALL say so. Any other undeclared field SHALL still
be refused.

#### Scenario: A windowed item in a plan without windows
- **WHEN** an agent adds an item with `window_start` and `window_end` to a plan whose schema lacks them
- **THEN** the item is saved, the plan's schema gains both fields, and the reply names the added fields

#### Scenario: A field Planning does not define
- **WHEN** an item carries an undeclared field `colour`
- **THEN** the write is refused as before

### Requirement: The window addition rides the write's authority
The field addition SHALL carry no authority check of its own and SHALL run only for a write that is permitted and
whose values are valid. A row refused after the addition, such as on a stale guard, MAY leave the optional pair
declared. Where the manifest cannot be revised automatically, the write SHALL be refused as before, naming the
fields to add.

#### Scenario: A refused write adds nothing
- **WHEN** the same write is refused by the capture settings
- **THEN** the plan's schema is unchanged

#### Scenario: A manifest that cannot be edited in place
- **WHEN** the plan's `fields` mapping is written in flow style
- **THEN** the write is refused and the message names `window_start` and `window_end` as the fields to add

#### Scenario: A curation step cannot add the window fields
- **WHEN** a curation step sets `window_start` on a plan whose schema lacks the window fields
- **THEN** the step is refused, the plan is unchanged, and the message names the missing fields and `add_plan_item` and `edit_plan_item`

### Requirement: Planning ships fixed values
Shipped kinds SHALL be `area`, `outcome`, `initiative`, and `work-item`. Shipped statuses SHALL be `candidate`, `planned`, `active`, `blocked`, `waiting`, `completed`, and `cancelled`; shipped priorities `critical`, `high`, `medium`, `low`, and `none`; shipped commitments `uncommitted`, `considering`, and `committed`; shipped horizons `inbox`, `week`, `month`, `quarter`, `year`, and `multi-year`. A vault MAY add values; a save SHALL NOT change a shipped value.

#### Scenario: The shipped statuses include waiting
- **WHEN** a caller lists the shipped Planning statuses
- **THEN** `waiting` is among them, with class `open` and `awaits` true
### Requirement: Planning accepts optional fields
The profile SHALL accept optional `health`, `window_start`, `window_end`, `area`, `parent`, `progress_evidence`, `execution`, `tags`, and manifest-declared domain fields. Shipped health values SHALL be `unknown`, `on-track`, `at-risk`, and `off-track`.

#### Scenario: A window field is optional
- **WHEN** an item carries no `window_start` or `window_end`
- **THEN** the item validates

### Requirement: Planning values are bounded
`collection_id` and `plan_id` SHALL be UUIDs; title SHALL be at most 512 UTF-8 bytes; body and each declared domain string SHALL reuse the existing 32 KiB value bound; tags SHALL contain at most 32 distinct non-empty strings of at most 128 UTF-8 bytes. Arrays and nested mappings SHALL be strict JSON-compatible values with no unknown reserved system fields.

#### Scenario: An over-long title refuses
- **WHEN** a write carries a title of more than 512 UTF-8 bytes
- **THEN** the write refuses and changes nothing
### Requirement: Planning writes accept authored fields only
Add `item` and update `changes` SHALL accept authored fields only and SHALL reject `type`, `collection_id`, `plan_id`, `schema_version`, `item_version`, and audit-marker mutation. Area/non-area kind conversion SHALL refuse after creation; deliverable kind changes MAY occur only among non-area kinds and SHALL validate the complete final state/hierarchy. The schema SHALL remain independent from templates and the Markdown body.

#### Scenario: A system field refuses
- **WHEN** an update carries `collection_id` in `changes`
- **THEN** the write refuses and changes nothing
### Requirement: Planning revision and rebaseline need exact guards
Revision SHALL require a complete manifest, exact current manifest hash, exact current container hash, and a concise reason. Rebaseline SHALL require both hashes, the exact currently reported positive gap codes, and a concise reason. Only the window addition of a Planning write is exempt.

#### Scenario: Revision without the container hash refuses
- **WHEN** a caller revises a Planning manifest without the current container hash
- **THEN** the revision refuses and changes nothing
### Requirement: Planning registry entries keep their shipped meaning
Shipped entries SHALL NOT be overridden or deprecated through a save, except that an overlay entry that differs from a shipped key keeps its own meaning in that vault. A status SHALL declare its planning `class` (`open`, `done`, or `dropped`) and MAY declare the boolean `awaits`; a kind SHALL declare `parents`, a list of registered kinds. `class` and `parents` SHALL be fixed once saved. Code SHALL branch on `class`, `awaits` and `parents`, never on a vault value.

#### Scenario: A shipped entry cannot be overridden
- **WHEN** the owner saves a vault entry for a shipped key that the vault never defined before
- **THEN** the save refuses and the shipped entry stays
### Requirement: A stored Planning value stays readable
A value equal to the stored item's value SHALL stay readable after its definition is deprecated or removed. A new or changed value SHALL be an active registered value. A caller that cannot admit the overlay SHALL see only shipped values, and a write that depends on a vault value SHALL refuse with `PLANNING_VALUES_UNAVAILABLE`. A status with no readable class SHALL count as not settled for the open-item rule.

#### Scenario: A removed value stays readable
- **WHEN** the registry no longer holds the value that a stored item uses
- **THEN** reading the item still returns that value

### Requirement: A Planning write enforces registry parents
A write SHALL enforce registry `parents` on the item it changes when the change can tighten them (a new item, a new kind or parent, a commitment that becomes `committed`, or a lifecycle that becomes `active`), and, when it changes an item's kind, on each direct child, refusing only a violation it introduces. Every other item SHALL keep the shipped kind rules, so a read never depends on the registry.

#### Scenario: A new item is checked against its kind's parents
- **WHEN** a write creates an item whose parent kind the registry does not allow
- **THEN** the write refuses and changes nothing

## MODIFIED Requirements

### Requirement: Minimal typed Planning core
Every Planning item SHALL declare `type: plan`, `collection_id`, `plan_id`, positive `schema_version`, non-empty `title`, one `kind`, and one `lifecycle`. Kind, status, priority, commitment, horizon, and health values SHALL come from the `planning-values` registry. Lifecycle SHALL be `active` or `archived`. Outcomes, initiatives, and work items SHALL also declare `status`, `priority`, `commitment`, and `horizon`. Areas SHALL omit status, priority, commitment, horizon, area, and parent.

#### Scenario: Minimal capture receives safe explicit defaults
- **WHEN** `add` receives only a title and no explicit structural fields
- **THEN** it creates an active-lifecycle work item with `candidate`, `none`, `uncommitted`, `inbox`, and `unknown` defaults and returns every authored/defaulted value

#### Scenario: Area does not require a delivery horizon
- **WHEN** a user creates an ongoing area without priority, commitment, or horizon
- **THEN** the item validates without pretending the area is a time-bounded goal

#### Scenario: Domain pack extends rather than forks core
- **WHEN** a Planning manifest adds valid typed domain fields, views, tags, or templates
- **THEN** the shared Planning semantics remain unchanged and the extra fields validate through the declared schema

#### Scenario: Unknown field remains visible as a direct-edit finding
- **WHEN** a human adds an undeclared property to an otherwise readable Planning item
- **THEN** inspection reports the schema violation without dropping, rewriting, or silently adopting the property

### Requirement: Planning manifests support guarded validation, revision, and rebaseline
Planning SHALL expose read-only create-mode and revision-mode manifest validation and guarded mutating revision and rebaseline. Both mutations SHALL preserve collection and Planning identity, append the profile-appropriate audit event, establish the required reader floor, and publish all affected canonical files atomically. One exception: a write that sets `window_start` or `window_end` on a plan lacking them adds both fields under its own authority and appends `plan_revise`.

#### Scenario: Revision preflight returns exact guards

- **WHEN** revision-mode validation accepts a complete replacement Planning manifest
- **THEN** it returns exactly the current expected manifest and container hashes needed by guarded revision and performs no write

#### Scenario: Stale Planning revision refuses

- **WHEN** the manifest or collection container changes after validation
- **THEN** revision refuses with the stable stale lifecycle error and changes no canonical or audit file

#### Scenario: Rebaseline acknowledges only measured gaps

- **WHEN** a caller supplies missing, extra, or stale audit gap codes to Planning rebaseline
- **THEN** it refuses rather than blessing unmeasured history or silently discarding a gap

#### Scenario: A windowed write revises the plan's schema
- **WHEN** a permitted write sets `window_start` on a plan whose schema lacks the window fields
- **THEN** the schema gains `window_start` and `window_end`, one `plan_revise` audit event records it, and the reply names the added fields
### Requirement: Planning values are a governed vocabulary registry
Planning SHALL read kind, status, priority, commitment, horizon, and health values from the `planning-values` registry: a shipped pack plus the vault overlay `_Schema/planning-values.yaml`, saved and restored through `schema_memory(subject="planning-values")`. Each entry key SHALL be `<field>.<value>`, and a Planning item SHALL store the bare value.

#### Scenario: A vault status is used and classified
- **WHEN** the owner saves `status.on-hold` with class `open` and triages a committed item to `on-hold`
- **THEN** `plan_memory` accepts it, the item counts as open for unreflected outcomes, and archiving it refuses

#### Scenario: A dropped vault status admits the archive
- **WHEN** an item moves to a vault status with class `dropped`
- **THEN** it leaves the open state and an update to lifecycle `archived` succeeds

#### Scenario: A restore keeps stored items readable
- **WHEN** the owner restores the registry version before the vault statuses were saved
- **THEN** query still returns the items that use them, an edit that leaves the status alone succeeds, and a new use of a removed status refuses

#### Scenario: A kind registered again with other parents keeps stored items readable
- **WHEN** the owner restores the version before `kind.epic` and saves `kind.epic` again with different `parents`
- **THEN** query and inspect still read the epics stored under the earlier parents

#### Scenario: A caller without the vault definitions cannot re-parent a vault kind
- **WHEN** a caller who cannot admit the overlay changes the parent of an item whose kind is a vault kind
- **THEN** the write refuses with `PLANNING_VALUES_UNAVAILABLE` and changes nothing

#### Scenario: Changing a parent's kind cannot strand its children
- **WHEN** a write changes an epic's kind to one its stories' registered `parents` do not name
- **THEN** the write refuses, and a caller who cannot read the stories' definitions gets `PLANNING_VALUES_UNAVAILABLE`

#### Scenario: Cleanup works after a kind is removed
- **WHEN** the owner decommits or archives an item whose kind the registry no longer holds
- **THEN** the write succeeds, because it cannot tighten the item's parent rule
