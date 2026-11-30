## ADDED Requirements

### Requirement: Recall serves current rows of the collections a turn reaches

`recall_context` SHALL serve a bounded `records` block with the newest released rows, read time and `query_records` call of each collection the turn resolves, routes to by claims, names exactly by title or alias, or selects as a method. A collection reached only through a weak route (a lexical partial, an ambiguous, carried or named match, a related lead or a skills-block turn item) SHALL get a header and the call. Store-held collections SHALL be read without a collection writer.

#### Scenario: A turn names a collection

- **WHEN** a turn names a Records collection exactly, by title or alias, and the collection holds rows whose read is bounded
- **THEN** the reply serves its newest rows with keys, state fields, dates, read time and the call that reads the rest

#### Scenario: A collection is reached only through a weak route

- **WHEN** a collection reaches the turn only as a lexical partial, an ambiguous, carried or named match, a related lead or a skills-block turn item
- **THEN** the reply serves the collection's header and the call that reads it, without rows

#### Scenario: The collection is store-held

- **WHEN** the reached collection is held in the collection store
- **THEN** recall serves its rows without binding a collection writer

### Requirement: The records block is honest about what it read

The block SHALL release only rows and fields the caller may read, and SHALL never count, show, order by or hint at a withheld value. It SHALL report a partial, header-only, unavailable or skipped read as such, state an unknown total as unknown rather than zero, and mark every truncated entry.

#### Scenario: Some rows or fields are withheld

- **WHEN** the caller may not read some rows or fields of a reached collection
- **THEN** the entry serves only readable values and gives no total it cannot release

#### Scenario: The read runs out of time or the store is busy

- **WHEN** the read hits its deadline, the store refuses it, or the recall budget is spent
- **THEN** the entry or block reports partial, header, unavailable or skipped, names the call that would read the rows, and leaves the agent's own query a reader

### Requirement: The reply's limits agree with the records block

The reply's `limits` SHALL NOT say that Records were not searched for a collection whose rows the `records` block serves, and SHALL NOT say that recall never reads Records rows. It SHALL keep naming a reached collection whose entry carries no rows and the call that reads it.

#### Scenario: A collection is served and another is not

- **WHEN** the `records` block serves rows for one reached collection and only a header for another
- **THEN** `limits` names only the second collection as not searched and points at `query_records` for it
