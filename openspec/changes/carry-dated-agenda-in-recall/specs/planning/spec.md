## ADDED Requirements

### Requirement: A status may mark an item as waiting on someone else
A Planning status entry MAY declare the boolean attribute `awaits`. Code SHALL branch on `awaits` as it branches
on `class`, and never on a status value. The shipped pack SHALL include `status.waiting` with class `open` and
`awaits: true`. A vault MAY declare `awaits` on its own statuses.

#### Scenario: A vault status that awaits
- **WHEN** the owner saves `status.pending-approval` with class `open` and `awaits: true`
- **THEN** open items in that status reach the agenda's waiting list

### Requirement: A pack that grows does not lock out a vault
When the vault overlay defines a key that the shipped pack also defines, the overlay SHALL still load.
- The shipped entry SHALL win.
- The vault's duplicate SHALL be reported as a finding.
- Items that store the bare value SHALL stay readable and writable.

#### Scenario: A vault already defined waiting
- **WHEN** a vault overlay saved `status.waiting` before the pack shipped it
- **THEN** the overlay's other values still load, `waiting` reads with the shipped class, and a finding names the
  duplicate

### Requirement: A Planning write adds Planning's own missing optional fields
Some Planning writes set one of Planning's own optional fields on a plan whose schema lacks it. Such a write SHALL
add that field, with its fixed Planning definition, to the plan's schema in the same transaction, and the reply
SHALL say so.
- The addition SHALL have no authority check of its own. It SHALL succeed exactly when the write it serves
  succeeds.
- Any other undeclared field SHALL still be refused.

#### Scenario: A windowed item in a plan without windows
- **WHEN** an agent adds an item with `window_start` and `window_end` to a plan whose schema lacks them
- **THEN** the item is saved, the plan's schema gains both fields, and the reply names the added fields

#### Scenario: A refused write adds nothing
- **WHEN** the same write is refused by the capture settings
- **THEN** the plan's schema is unchanged

#### Scenario: A field Planning does not define
- **WHEN** an item carries an undeclared field `colour`
- **THEN** the write is refused as before
