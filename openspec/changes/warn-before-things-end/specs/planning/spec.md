## ADDED Requirements

### Requirement: A Planning write that puts an item off adds the deferral
A Planning write that sets `deferred_until` on a plan whose `follow_up` names no field for the day SHALL add `deferred_until` as a date and `deferral_note` as a string, and name both in `follow_up`, in the way in which a write adds the window fields. Every `follow_up` needs an owner field, so without one the write SHALL also add an optional string field `owner`, with no value. It SHALL NOT change an answer that the plan already gives on whose items it holds.

#### Scenario: A plan from before
- **WHEN** an agent sets `deferred_until` on an item of a plan that has no `follow_up`
- **THEN** the item is saved, the plan gains the three fields and a `follow_up` that names them, and the reply says that the plan has a field for the day
- **AND** the agenda still counts the plan among those that do not say whose items they hold

#### Scenario: A refused write adds nothing
- **WHEN** a put-off is refused for its value or for another field
- **THEN** the plan's manifest is unchanged

#### Scenario: A curation step
- **WHEN** a curation step sets `deferred_until` on a plan that names no field for it
- **THEN** the step is refused, the plan is unchanged, and the message gives the fields, the `follow_up` to declare, and `add_plan_item` and `edit_plan_item`

#### Scenario: The fields are there already
- **WHEN** a plan declares all three fields and no `follow_up`, and an agent sets `deferred_until`
- **THEN** the write adds the `follow_up` alone, and the reply says that the plan has a field for the day

### Requirement: A put-off keeps the field that the plan names for it
A put-off SHALL add nothing to a plan that names its own field for the day, and nothing where a field named `owner` or `deferred_until` has a type that `follow_up` does not take. A write that then sets a field which the plan does not declare SHALL be refused, and the message SHALL say what to change.

#### Scenario: A plan with its own field
- **WHEN** a plan declares `follow_up: {owner: who, deferred_until: later}` and an agent sets `deferred_until`
- **THEN** the write is refused, the plan is unchanged, and the message names `later`

#### Scenario: A field in the way
- **WHEN** a plan holds a link field `owner` and no `follow_up`, and an agent sets `deferred_until`
- **THEN** the write is refused, and the message says to revise the plan with a date field and a `follow_up` that names it

### Requirement: A day that the plan does not read is named in the reply
When a plan declares a field `deferred_until` and its `follow_up` names another field for the day, a write that sets `deferred_until` alone SHALL be saved, and the reply SHALL say that the item is not put off and name the field that the plan reads.

#### Scenario: Two date fields
- **GIVEN** a plan that declares `deferred_until` and `later`, with `follow_up: {owner: who, deferred_until: later}`
- **WHEN** an agent sets `deferred_until` on an item
- **THEN** the value is saved, and the reply says that the item is not put off yet and names `later`

### Requirement: A put-off past the date of an item names both days
When a write puts an item off to a day after its end or its due day, in the field that the plan reads for it, the write SHALL be saved. The reply SHALL name each of those dates, say that they stay, and name the day before which nothing raises the item.

#### Scenario: A voucher put off too far
- **GIVEN** an item dated on the 11th
- **WHEN** an agent puts it off to the 18th
- **THEN** the item is put off, and the reply says that its date stays the 11th and that nothing raises it before the 18th

### Requirement: The shipped example of a plan names its deferral
The plan example that `records.describe` serves SHALL declare `owner`, `deferred_until` and `deferral_note`, and a `follow_up` that names them.

#### Scenario: The first plan
- **WHEN** an agent makes a person's first plan from the example, and puts an item off by a week
- **THEN** the write adds nothing to the plan, and no conversation before that day raises the item

## MODIFIED Requirements

### Requirement: A Planning write adds Planning's window fields
A Planning write that sets `window_start` or `window_end` on a plan whose schema lacks either SHALL add both
fields, with their fixed Planning definitions, and the reply SHALL say so. Any other undeclared field SHALL still
be refused, except the fields that a put-off adds.

#### Scenario: A windowed item in a plan without windows
- **WHEN** an agent adds an item with `window_start` and `window_end` to a plan whose schema lacks them
- **THEN** the item is saved, the plan's schema gains both fields, and the reply names the added fields

#### Scenario: A field Planning does not define
- **WHEN** an item carries an undeclared field `colour`
- **THEN** the write is refused as before

### Requirement: Planning manifests support guarded validation, revision, and rebaseline
Planning SHALL expose read-only create-mode and revision-mode manifest validation and guarded mutating revision and rebaseline. Both mutations SHALL preserve collection and Planning identity, append the profile-appropriate audit event, establish the required reader floor, and publish all affected canonical files atomically. Under its own authority, a write that sets `window_start` or `window_end`, or puts an item off, adds the fields that the plan lacks and appends `plan_revise`.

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
