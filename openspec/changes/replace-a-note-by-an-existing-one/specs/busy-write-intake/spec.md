## ADDED Requirements

### Requirement: A replacement that has to queue names its newer note exactly

Before a call with `by` queues, the intake SHALL refuse a `by` that names no note for certain. It SHALL also refuse a title or a file name, because a save that runs first may give it to another note. Neither refusal SHALL offer to redeem the call. A path, a reference and a short id are exact.

#### Scenario: A replacement names a note whose own save still waits

- **WHEN** a queued `remember` will create a page, and a busy `replace_memory` names that page in `by`
- **THEN** the replacement gets `NOT_FOUND`, and the refusal says to send it again after the save that writes the note
- **AND** the intake holds only the earlier save

#### Scenario: A call that has to queue names the newer note by its title

- **WHEN** a busy `replace_memory` names an existing note in `by` by its title
- **THEN** it gets `AMBIGUOUS_REFERENCE` with the reference of that note, and nothing is queued or kept
- **AND** the same call with that reference, the note's path or its short id queues and links that note

## MODIFIED Requirements

### Requirement: A save whose target or source does not exist is refused before queueing

Before a save queues, the intake SHALL refuse an `observe_memory` or `replace_memory` save whose page, a `record_memory` or `plan_memory` save whose collection title, or a `remember` or `edit_memory` save whose cited source does not exist, with its commit's code. The refusal SHALL stand only while no save that is open, accepted since the check began or in flight may supply what is missing. A spent budget, a cold index or an unreadable queue SHALL queue the save. `by` follows its own requirement.

#### Scenario: A mistyped page behind an unrelated queued note is refused

- **WHEN** a queued `remember` will create a page whose title and file name differ from the name that a busy `observe_memory` sends
- **AND** no page has that name
- **THEN** the observation gets `NOT_FOUND` with the closest titles, or the step that finds or creates the page
- **AND** the intake holds only the earlier save

#### Scenario: An observation names a queued note by the file name it will get

- **WHEN** a queued `remember` will create a page
- **AND** a busy `observe_memory` names that page by its title or by the file name that its title or slug gives it
- **THEN** the observation queues and lands on the page after the note

#### Scenario: A queued save may add the cited source

- **WHEN** a busy `remember` cites a source that does not exist
- **AND** a save that may add a page is open
- **THEN** the note queues and its replay judges the citation

#### Scenario: A mistyped collection title behind a queued note is refused

- **WHEN** a busy `record_memory` append names a collection title that no collection has
- **AND** no open save may give a collection that title
- **THEN** the append gets the commit's refusal at once
