## MODIFIED Requirements

### Requirement: Read-only activation operation
The product SHALL expose a read-only `activate_context` that takes a non-empty `turn`, an optional `max_chars` (clamped to
500..20000), `purpose` and `include_timings`, and returns a working-memory packet. MCP, the CLI and REST
(`/api/activate_context`) SHALL reach one leaf function. It SHALL perform no vault write, SHALL NOT change the hits, order or
envelope of `ask_memory`/`find`, and SHALL run no model other than the retrieval scorers that ordinary recall runs.

#### Scenario: Same packet on every door
- **WHEN** the same turn is submitted through MCP, the CLI and the REST facade against
  the same vault state and index generation
- **THEN** the three responses carry the same anchors, roles, units, pointers and
  budget accounting

#### Scenario: Ordinary recall is untouched
- **WHEN** `ask_memory` is called with any arguments before and after this change is
  installed and the activation index exists
- **THEN** its hits, ordering and envelope are byte-identical

#### Scenario: Kill switch abstains without building
- **WHEN** `EXOMEM_DISABLE_WORKING_SET` is set in the server process
- **THEN** `activate_context` returns a packet with `abstained: true` and
  `abstention.reason = "disabled"`, no activation index is created or opened, and the
  tool remains on the surface so the tool-surface digest is independent of the switch

#### Scenario: No size named
- **WHEN** a command or API caller names no `max_chars`
- **THEN** the packet is compiled for 20000 characters, and a compact connector reply is bounded as
  "A recall reply keeps what the turn needs" says

## ADDED Requirements

### Requirement: A Shortened Line Says That It Goes On
A line of prose that a recall shortens SHALL end at its last whole sentence, else its
last whole word, followed by a mark that it goes on. It SHALL NOT read as a finished
statement. A list value SHALL be served whole up to 400 characters.

#### Scenario: A qualification after the cut
- **WHEN** a value holds a statement and, past the cut, a sentence that limits it
- **THEN** the served value shows that it goes on


### Requirement: A recall reply keeps what the turn needs
A compact connector reply for a caller that names no `max_chars` SHALL cut what the turn can do without to 6000
characters, and SHALL grow beyond that for rows, positions, standing lines, rules in force, what falls due, choices and
the first three leads, up to 20000 bytes of UTF-8. A named `max_chars` SHALL bound the reply. Each reply SHALL name what
it left out.

#### Scenario: Rows are longer than the list bound
- **WHEN** the rows found for a turn do not fit 6000 characters with the rest
- **THEN** every row the block holds is in the reply, and general lists are named in `omitted`

#### Scenario: A named size
- **WHEN** the caller names a `max_chars` that an answer fits
- **THEN** the reply is no longer than that

### Requirement: A recall is never refused for lack of room
A recall SHALL answer at every `max_chars`. Notices on earlier saves SHALL shorten, and then go, before the reply holds
less of what memory found. Where the size asked holds no answer, the reply SHALL take the smallest larger size that holds
one, up to 20000.

#### Scenario: A small size beside old save notices
- **WHEN** a login with failed saves asks for a recall at 500 characters
- **THEN** the reply is an answer and no error

#### Scenario: Room for one of the two
- **WHEN** the size holds the notices or what the turn found, and not both
- **THEN** the reply holds what the turn found

### Requirement: A list shows a row only to a turn that names it
A recall SHALL give a collection's line the row that states it only when the turn holds the collection's title or a short
named value of that row, as whole words. Otherwise the line SHALL keep its title and reference and no row. A state that
could not be read SHALL stay.

#### Scenario: An ask about something else
- **WHEN** a turn names neither a served collection nor anything in its row
- **THEN** the collection's line carries no row

#### Scenario: The list is named
- **WHEN** a turn holds the collection's whole title
- **THEN** its line carries the row

### Requirement: A list's row is dated by the field its schema declares
Where a collection's schema declares one date or date-time field, the row that states the collection SHALL be chosen by
that field. A row that no date field orders SHALL say that it is one row of the list.

#### Scenario: A date under the owner's own field name
- **WHEN** a schema's single date field has a name of the owner's choice
- **THEN** the line states the latest row by that field

#### Scenario: Rows without a date
- **WHEN** the rows have no date to order them
- **THEN** the line says that it is one row of the list
