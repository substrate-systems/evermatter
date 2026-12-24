## ADDED Requirements

### Requirement: A removal is its own event in the record history

In the record store a removal SHALL be an event in the collection's chain. For each older event and collection description that held the words, and always for a collection's import, it SHALL keep the old check number and one of what is stored after the cut. The checker SHALL accept a named event or description only when the old number is the named one and the new one fits what is stored; the newest removal counts. Every other event SHALL be checked as before.

#### Scenario: Writing works after a removal

- **GIVEN** words were removed from a typed collection and from an imported collection
- **WHEN** the program restarts
- **THEN** a new row can be saved, the history can be read and a copy of the store verifies

#### Scenario: History that no removal stands behind

- **WHEN** history is changed with no removal event that names the change, even with a mark outside the chain; or a named event is changed again; or the newest removal event is taken out
- **THEN** the checker refuses the history

#### Scenario: A named event in another form

- **WHEN** a removal names an event that lost a version, an effect, a source or its row, holds more than an event of its kind writes, or was given another operation or an earlier description while what it wrote is still stored, with the number of that form
- **THEN** the checker refuses the history
- **AND** an event of a kind that the checker does not know is refused when a removal names it

#### Scenario: A version put under another event

- **WHEN** a removal names an event whose version was put under the import or under another event of one row
- **THEN** the checker refuses the history, also when the removal names the import as well, because the event is left without its version
- **AND** a version that the import wrote is accepted only under the import, with a number that covers it

#### Scenario: A second removal from the same row

- **WHEN** a second statement is forgotten from the same row
- **THEN** writing, history reads and the check of a store copy work again
- **AND** only the newest new number of an event is compared

#### Scenario: An imported collection still exports

- **WHEN** an imported collection is exported after a removal
- **THEN** the export succeeds

### Requirement: What rests on a removal alone is said

Once words of an event are replaced, nobody can make its own number again. The checker SHALL then prove that it is one complete event of its kind that fits the rows and events around it. That it was the same event before, with every source, time fact and time stamp, rests on the removal. An inspection of a collection SHALL say in a sentence for how many changes and descriptions the history no longer proves that they are as first saved, and nothing of it where no removal is.

#### Scenario: A collection is inspected after a removal

- **WHEN** a removal cut two events and one description of a collection and the owner inspects the collection
- **THEN** the reply says that the history can be read and checked, but for two changes and one description no longer proves that they are as first saved
- **AND** it holds none of the words

### Requirement: Stored numbers stay so that neighbour events verify

A cut event, version or description SHALL keep its own stored number; only the removal event SHALL carry the new one. An update or a retraction that follows a cut version, and an event under a cut description, SHALL be checked as before, against the stored numbers. No removal needs to name them.

#### Scenario: An update and a retraction after a cut version

- **GIVEN** words are cut from a version that a later event updates and from one that a later event retracts
- **WHEN** the program restarts and checks the history from its first event
- **THEN** both later events verify and a new row can be saved

#### Scenario: A collection description

- **GIVEN** an earlier collection description holds the words and fifty ordinary events stand under it
- **WHEN** a removal completes
- **THEN** the description holds none of the words and the fifty events verify
- **AND** a description changed with no removal event that names it is refused

### Requirement: The new check number covers a fixed list

The check number of a cut event SHALL cover a fixed list with a format number: the fields of the event's own number, its effects, each version by its stored number and the number of its cut values, its sources, its time facts and, for an imported event, the number of its original text after the cut. For a description it SHALL cover the text and the fields declared in it. It SHALL NOT cover whole table rows, so that a later column or another stored form of values does not break it.

#### Scenario: An upgrade after a removal

- **WHEN** a later release adds a column to a history table or stores values in another form
- **THEN** events that were cut before the upgrade still verify

#### Scenario: The original text of an imported event

- **WHEN** words are cut from the original text that an imported event keeps
- **THEN** the event verifies under the removal
- **AND** a later change to that text with no removal event is refused

### Requirement: The checker ships one release before any removal

A release that checks removal events, marked as a step of the record store's version number, SHALL ship at least one release before the first release that can make one. A program older than that checker SHALL refuse every store that the checker release has migrated, with or without a removal, and SHALL change nothing in it. The checker release SHALL be able to read, verify and write a record store with everything that a removal wrote there.

#### Scenario: An older program opens a migrated store

- **WHEN** a program older than the checker opens a migrated store, with or without a removal
- **THEN** it refuses the store and the store's bytes are unchanged

#### Scenario: The release before removal

- **WHEN** the first release that can remove ships
- **THEN** the release before it already verifies a removal event

#### Scenario: Back to the checker release

- **WHEN** a removal has completed and the checker release opens the record store
- **THEN** the history verifies and a new row can be saved
