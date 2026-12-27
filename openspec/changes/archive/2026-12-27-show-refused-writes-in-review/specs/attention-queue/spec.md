## ADDED Requirements

### Requirement: Refused Records writes are a default attention category

The audit SHALL register a `held_record_writes` category with one finding for each write that a collection refused and kept, until it is finished or discarded. A finding SHALL name the saved copy, the collection, the held reference, the attempted action and the failing field, never a value, and its detail SHALL say how to finish that write. The category SHALL join the default union after `collection_view_corrections` and list only what the audience may read. When an input cannot be read, its coverage SHALL be unknown.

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
