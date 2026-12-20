## ADDED Requirements

### Requirement: A plan lists the owner values that mean the vault owner
A plan manifest MAY declare `follow_up.vault_owner`: at most 32 distinct non-empty strings, each a value of the
`owner` field. It SHALL require `owner`, except for `[]`. An `owner` field that declares choices limits the list to
them. `vault_owner: []` says that the plan holds none of the owner's follow-ups. A Records manifest SHALL NOT declare it.
Create and revise SHALL refuse a breach, save nothing and name the fix. Code SHALL NOT name an owner value.

#### Scenario: A vault owner list
- **WHEN** a plan declares `follow_up: {owner: assignee, vault_owner: [me]}` and `assignee` is a string field
- **THEN** the manifest is accepted

#### Scenario: A list without an owner field
- **WHEN** a manifest declares `follow_up: {vault_owner: [me]}`
- **THEN** the manifest is refused with a message that asks for `owner`

#### Scenario: A value that the owner field does not offer
- **WHEN** the `assignee` field declares the choices `me` and `team` and `vault_owner` lists `them`
- **THEN** the manifest is refused with a message that names `them` and the choices

#### Scenario: A plan that holds none of the owner's items
- **WHEN** a plan declares `follow_up: {owner: assignee, vault_owner: []}`
- **THEN** the manifest is accepted, and the agenda names nothing for the plan under `owner_not_declared`

#### Scenario: A plan with no owner field that holds none of the owner's items
- **WHEN** a plan declares `follow_up: {vault_owner: []}` and has no owner field
- **THEN** the manifest is accepted, and the agenda names nothing for the plan under `owner_not_declared`

#### Scenario: A Records collection
- **WHEN** a Records manifest declares `follow_up: {owner: assignee, vault_owner: [me]}`
- **THEN** the manifest is refused with a message that names `vault_owner` and says to keep the follow-up in a plan item

#### Scenario: The list changes
- **WHEN** the owner revises a plan to add a value to `vault_owner`
- **THEN** the next recall counts the plan's matching items, and the plan does not warm

### Requirement: A plan may count an empty owner as the vault owner
A plan manifest MAY set `follow_up.vault_owner_default` to true. An item whose owner value is empty, or that sits in
a plan with no `owner` field, then counts as the owner's. The key SHALL be a boolean. It SHALL NOT combine with
`vault_owner: []`. A Records manifest SHALL NOT declare it. Create and revise SHALL refuse a breach, save nothing
and name the fix.

#### Scenario: A plan with no owner field
- **WHEN** a plan declares `follow_up: {vault_owner_default: true}` and has no owner field
- **THEN** the manifest is accepted, and every agreed, open, undated item of the plan counts as the owner's

#### Scenario: A contradiction
- **WHEN** a manifest declares `vault_owner: []` and `vault_owner_default: true`
- **THEN** the manifest is refused with a message that asks to remove one of them

#### Scenario: A default that changes
- **WHEN** the owner revises a plan to set `vault_owner_default`
- **THEN** the next recall counts the plan's empty-owner items, and the plan does not warm

### Requirement: A Planning date index entry holds the follow-up values
An entry for a Planning row SHALL also hold the row's raw `commitment` value, the raw value of its `follow_up.owner`
field, and its `follow_up.deferred_until` value with its kind. A value that is not a non-empty string SHALL be
stored as null. The entry SHALL hold no deferral words. The write that saves, changes or retracts the row SHALL
update these values in the same transaction.

#### Scenario: An edit moves an agreed item
- **WHEN** the owner edits a plan item to set `deferred_until` to tomorrow
- **THEN** the same write updates the entry, and the next recall counts the item under `put_off`

### Requirement: The follow-up values warm the plans that need them
The upgrade that adds the follow-up values SHALL reset every plan's index to warming with the cause `upgrade`, and
SHALL leave Records collections ready. A `follow_up` declaration that names, as `owner` or `deferred_until`, a field
that rows already hold SHALL reset the plan to warming. A change of `vault_owner` or `vault_owner_default` SHALL NOT.

#### Scenario: The upgrade
- **WHEN** a store at the previous schema holds two plans and one dated Records collection and this release opens it
- **THEN** both plans read as warming with cause `upgrade`, the Records collection stays ready and no row is lost
- **AND** the agenda shows none of the two plans' parts, dated parts included, until each backfill finishes

#### Scenario: A follow-up declared on a populated field
- **WHEN** the owner revises a plan so that `follow_up.owner` names a field that rows already hold
- **THEN** the plan reads as warming with cause `declaration` until its backfill finishes

#### Scenario: A follow-up declared on a new field
- **WHEN** the owner revises a plan to add an optional `assignee` field and `follow_up: {owner: assignee}`
- **THEN** the plan stays ready and no stored row is rewritten

## MODIFIED Requirements

### Requirement: A collection declares who follows up a row
A collection manifest MAY declare `follow_up`. `owner` SHALL name a field of type `string` or `enum`, and is required
unless `vault_owner_default` is true or `vault_owner` is `[]`. `deferred_until` MAY name a field of type `date` or `datetime`.
`deferral_note` MAY name a `string` field and SHALL require `deferred_until`. A derived collection SHALL NOT
declare it. Create and revise SHALL refuse a breach and save nothing. A collection type SHALL NOT supply a default
declaration.

#### Scenario: An owner field of the wrong type
- **WHEN** a manifest declares `follow_up: {owner: due_on}` and `due_on` is a date field
- **THEN** the manifest is refused with a message that names `due_on` and the allowed types

#### Scenario: A note without a date
- **WHEN** a manifest declares `follow_up: {owner: assignee, deferral_note: why}`
- **THEN** the manifest is refused with a message that asks for `deferred_until`

#### Scenario: A revise adds an invalid declaration
- **WHEN** a revise adds `follow_up` naming a field that the schema does not declare
- **THEN** the revise is refused and the stored manifest is unchanged

#### Scenario: A valid declaration
- **WHEN** a manifest declares `follow_up: {owner: assignee, deferred_until: snooze_until, deferral_note: why}`
  with a string, a date and a string field
- **THEN** the manifest is accepted

#### Scenario: An existing plan gains the declaration
- **WHEN** the owner revises an existing plan to add an optional `assignee` field and
  `follow_up: {owner: assignee}`
- **THEN** the revise is accepted and no stored row of the plan is rewritten

#### Scenario: No owner field and no default
- **WHEN** a manifest declares `follow_up: {deferred_until: snooze_until}`
- **THEN** the manifest is refused with a message that asks for `owner` or `vault_owner_default`

### Requirement: A follow-up declaration is read when rows are served
A reader SHALL read a collection's `follow_up` fields from each row when it serves the row. Only the date index
SHALL hold two of them, `owner` and `deferred_until`, to place a plan item in a part. A change of the declaration
SHALL take effect on the next read, or the plan SHALL read as warming. A manifest stored with an invalid
`follow_up` SHALL stay readable, its rows SHALL serve no owner values, and a reader that reports coverage SHALL name
the declaration as invalid rather than absent.

#### Scenario: A declaration is added
- **WHEN** the owner revises a plan to add an empty `assignee` field and declare `follow_up` for it, then reads
  the census straight after
- **THEN** the census serves the plan's owner values with no warming entry

#### Scenario: An older invalid declaration
- **WHEN** a stored manifest carries a `follow_up` that names a missing field
- **THEN** its collection still reads, its rows serve null owner values, the census names it as
  `invalid_follow_up`, and its next create or revise refuses
