## MODIFIED Requirements

### Requirement: A Planning value that the vault does not define is refused before queueing

For store-owned Planning saves, the intake SHALL check supplied values, including an add's explicit null, against Planning and field rules. It SHALL give a value refusal only if the normal route is open, this is the writer's first refusal, and any required store read below succeeds. Otherwise it SHALL queue.

#### Scenario: A Planning status outside the Planning values behind the queue is refused at once

- **WHEN** an owner sends a `plan_memory` add whose `status` is null or not one of the vault's Planning statuses
- **AND** the collection is store-owned and its save route is open
- **AND** earlier saves are still queued
- **AND** there is no open queued save of a command that declares `sets_any_frontmatter_field`, and no open `record_memory` or `plan_memory` save carrying `manifest_text`
- **THEN** the call returns `INVALID_PLAN` with the statuses that the vault defines
- **AND** the intake holds only the earlier saves

#### Scenario: The busy check honours a disabled summary route

- **WHEN** an owner sends a `plan_memory` add with an undeclared enum value to a store-owned summary collection
- **AND** the summary release gate is off and the store is busy
- **THEN** the save queues for the route's own refusal at replay without disclosing the collection's enum values

#### Scenario: A read-only Cloud cell refuses a save with a backlog

- **WHEN** a Cloud cell is in read-only mode, the store is busy and an earlier save is queued
- **AND** an owner sends a Planning save with an undeclared value
- **THEN** the ordinary dispatcher refuses the write with `VAULT_READ_ONLY`
- **AND** the intake holds only the earlier save and discloses no allowed values
- **AND** the earlier save still lands, because the cell admitted it before the mode began

#### Scenario: A busy add to a file collection is queued

- **WHEN** an owner sends a `plan_memory` add with an undeclared enum value to a file-backed collection
- **AND** earlier saves are still queued
- **THEN** the save is queued
- **AND** its replay gives the same refusal as a direct add
