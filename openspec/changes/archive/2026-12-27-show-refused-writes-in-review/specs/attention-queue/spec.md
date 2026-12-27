## ADDED Requirements

### Requirement: Refused Records writes are a default attention category

The audit SHALL register a `held_record_writes` category with one finding for each write that a collection refused and kept, until it is finished or discarded. The category SHALL join the default union after `collection_view_corrections` and list only what the audience may read. When an input cannot be read or decided, its coverage SHALL be unknown, but a hidden refused write SHALL NOT change a restricted caller's answer.

#### Scenario: A refused write appears in the default review

- **WHEN** an append refuses for a value of the wrong type and the collection keeps the write
- **THEN** the default attention view lists the saved copy under `held_record_writes`
- **AND** finishing the write with its held reference removes the item on the next read

#### Scenario: A withheld refused write is absent

- **WHEN** release rules withhold the refused write from the requesting audience
- **THEN** that audience's attention view contains no item for it

#### Scenario: An unreadable saved copy is not counted as none

- **WHEN** one of two saved copies cannot be read
- **THEN** the readable one is listed
- **AND** the category's count is unknown

#### Scenario: A collection whose rows cannot all be decided

- **WHEN** a collection holds a refused write and its release is too large to decide row by row
- **THEN** the refused write is still listed, or the category's count is unknown

#### Scenario: Access rules that cannot be read

- **WHEN** the rules that decide the release cannot be read
- **THEN** the category's count is unknown, whether or not a refused write exists

### Requirement: A refused write's finding says how to finish it

A `held_record_writes` finding SHALL name the saved copy, the collection, the held reference, the attempted action and the failing field, never a value. Its detail SHALL say how to finish that write. It SHALL show text from a saved copy only where that text is a known action, a time or a field that the collection declares.

#### Scenario: A saved copy that carries other text as its action

- **WHEN** a plain-file copy names an action that is neither an append nor an update
- **THEN** the finding does not repeat that text
