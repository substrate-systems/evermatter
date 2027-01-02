## ADDED Requirements

### Requirement: An add with a day is saved without the planning state that does not fit
An add with a title and a day that only its `status`, `commitment` or `horizon`, or a missing parent, refuses SHALL be saved without the smallest set of those three values that lets the checks of the save pass. Of two equal sets, the horizon SHALL go before the status, and the status before the commitment. The reply SHALL say what was left out and what it would need. Any other add, and every update, triage and curation step, SHALL be refused as before.

#### Scenario: A horizon that does not exist
- **WHEN** an agent adds an item with a window, status `planned`, commitment `committed`, horizon `now` and no parent
- **THEN** the item is saved with its window as a committed candidate in the inbox
- **AND** the reply says that `planned` and `now` were left out, and that a planned item needs a horizon and a parent item

#### Scenario: A planned item in the inbox
- **WHEN** an agent adds an item with a window, status `planned`, commitment `committed`, horizon `inbox` and no parent
- **THEN** the item is saved with its window as a committed candidate in the inbox
- **AND** the reply says that `planned` was left out

#### Scenario: A planned item without a commitment or a horizon
- **WHEN** an agent adds an item with `window_end` and status `planned`, and with no commitment and no horizon
- **THEN** the item is saved with its day as an uncommitted candidate in the inbox
- **AND** the reply says that `planned` was left out, and that it needs a commitment and a horizon

#### Scenario: A planned item whose parent exists
- **WHEN** an agent adds a committed, planned work item with a window, horizon `week` and a parent that its kind takes
- **THEN** the item is saved as sent, and the reply names nothing that was left out

#### Scenario: An update stays refused
- **WHEN** an agent updates an uncommitted inbox item with status `planned` and a window
- **THEN** the update is refused as before, and the item is unchanged

#### Scenario: A status that the registry does not hold
- **WHEN** an agent adds an item with a window and status `done`, which the registry does not hold
- **THEN** the add is refused, and the message names the registered statuses

#### Scenario: A day in a field of the plan
- **WHEN** a plan declares a due field in `dated`, and an agent adds an item with that field and status `planned`
- **THEN** the item is saved with its due day, as with a window

#### Scenario: A status that is not open
- **WHEN** an agent adds an item with a window, status `completed`, commitment `committed` and horizon `week`
- **THEN** the horizon is left out and the status stays, since a status is left out only when the registry classes it `open`

#### Scenario: Another value is wrong too
- **WHEN** an agent adds an item with status `planned` and a window whose date, field, kind or reference is wrong
- **THEN** the add is refused as before, and nothing is saved

#### Scenario: The check before a save queues
- **WHEN** the server checks an add before it queues it
- **THEN** it judges the item that the save would store, so the check and the save give one answer

#### Scenario: The save waited in the queue
- **WHEN** a queued add, or an add that landed after its caller left, lands without one of these values
- **THEN** the item is stored once, and the save stays listed as incomplete with its input and the sentence that names what was left out
