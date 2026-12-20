## ADDED Requirements

### Requirement: A collection declares who follows up a row
A collection manifest MAY declare `follow_up`. `owner` SHALL name a field of type `string` or `enum` and is
required. `deferred_until` MAY name a field of type `date` or `datetime`. `deferral_note` MAY name a `string`
field and SHALL require `deferred_until`. A derived collection SHALL NOT declare it. Create and revise SHALL refuse
a manifest that breaks this, and nothing SHALL be saved. A collection type SHALL NOT supply a default
declaration; each collection declares its own.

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

### Requirement: A follow-up declaration is read when rows are served
A reader SHALL read a collection's `follow_up` fields from each row when it serves the row. No index SHALL hold
them. A change of the declaration SHALL take effect on the next read. A manifest stored with an invalid
`follow_up` SHALL stay readable, its rows SHALL serve no owner values, and a reader that reports coverage SHALL
name the declaration as invalid rather than absent.

#### Scenario: A declaration is added
- **WHEN** the owner revises a plan to declare `follow_up` and reads the census straight after
- **THEN** the census serves the plan's owner values with no warming entry

#### Scenario: An older invalid declaration
- **WHEN** a stored manifest carries a `follow_up` that names a missing field
- **THEN** its collection still reads, its rows serve null owner values, the census names it as
  `invalid_follow_up`, and its next create or revise refuses
