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
- **THEN** the packet may hold 20000 characters, and a compact connector reply is bounded as
  "A recall reply keeps what the turn needs" says

## ADDED Requirements

### Requirement: A Shortened Line Says That It Goes On
A line of prose that a recall shortens SHALL end at its last whole sentence, else its
last whole word, followed by a mark that it goes on. It SHALL NOT read as a finished
statement. A list value SHALL be served whole up to 400 characters in a compact connector reply, and up to 80 in every
other packet.

#### Scenario: A qualification after the cut
- **WHEN** a value holds a statement and, past the cut, a sentence that limits it
- **THEN** the served value shows that it goes on


### Requirement: A recall reply keeps what the turn needs
A compact connector reply for a caller that names no `max_chars` SHALL cut what the turn can do without to 6000
characters, and SHALL grow beyond that for rows, positions, standing lines, rules in force, what falls due, choices and
the first three leads, up to 20000 characters. A named `max_chars` SHALL bound the reply. Each reply SHALL name what
it left out.

#### Scenario: Rows are longer than the list bound
- **WHEN** the rows found for a turn do not fit 6000 characters with the rest
- **THEN** every row the block holds is in the reply, and general lists are named in `omitted`

#### Scenario: A named size
- **WHEN** the caller names a `max_chars` that an answer fits
- **THEN** the reply is no longer than that

### Requirement: A larger reply brings no weaker pages
The map, the turn slice and the leads SHALL be chosen for at most 8000 characters, and for 6000 where the command line,
the API or a full reply names no `max_chars`. The room above that size SHALL keep what was chosen and SHALL bring one
more lead only for a page that the turn names: the turn routes to it, or it is a current compiled page and one sentence of
the turn holds two of the title's words. Such a lead SHALL stand in the order in which the leads were ranked.

#### Scenario: Pages that share only a word
- **WHEN** a turn shares one word with many pages and names none of them
- **THEN** a packet of 20000 characters holds the leads that a packet of 8000 holds

#### Scenario: Two things are named in one question
- **WHEN** a turn asks about one kind of event for two things, and the notes of both do not fit the size that leads are
  chosen for
- **THEN** a packet with room above that size leads to the notes of both

### Requirement: A packet that nobody cuts keeps the smaller bounds
The shipped bounds of the rules in force and of the record rows, 8000 characters each, SHALL hold only in a compact
connector reply, which is cut to its size after it is compiled. In every other packet the rules SHALL take at most 2400
characters, the record rows at most 2000, and a list's line at most 200, which then says how many of the named rows it
shows. A bound that the vault's own file sets SHALL hold in every packet.

#### Scenario: The prompt hook meets many long rules
- **WHEN** a turn reaches more long rules than the prompt hook has room for
- **THEN** the hook shows its recall with the rules that fit, and counts the rest

#### Scenario: The prompt hook meets long values
- **WHEN** a turn reaches a list whose rows hold long values
- **THEN** the hook shows the rows that it showed before this change

#### Scenario: The vault sets its own bound
- **WHEN** the vault's conventions file sets `standing_rules_max_chars`
- **THEN** that value holds in the connector's reply and in the hook's packet

### Requirement: A recall is never refused for lack of room
A recall SHALL answer at every `max_chars`. Notices on earlier saves SHALL shorten before the reply holds less of what
memory found, and SHALL go before it is no answer, except for a line that says that a save stored something wrong. Where the size asked holds no answer, the size SHALL be doubled until an answer fits, up to
20000.

#### Scenario: A small size beside old save notices
- **WHEN** a login with failed saves asks for a recall at 500 characters
- **THEN** the reply is an answer and no error

#### Scenario: Room for one of the two
- **WHEN** the size holds the notices or what the turn found, and not both
- **THEN** the reply holds what the turn found

### Requirement: A list shows a row only to a turn that names it
A recall SHALL give a collection's line a row only when the turn holds, as whole words, the collection's title or a short
named value of a row other than its state. Otherwise the line SHALL keep its title and reference and no row. A word with
hyphens and the same word with spaces SHALL be one name, and a part of it none. Of a list that is kept in files, a
value of a row SHALL count only for a caller from whom nothing could be withheld.

#### Scenario: Which rows the line shows
- **WHEN** a turn names values that rows of the list hold
- **THEN** the line of a compact connector reply shows those rows, each up to 400 characters, newest first and at most
  five, and says how many there are when more than one

#### Scenario: The cut drops the map
- **WHEN** a reply must be cut and drops the general lines of the map
- **THEN** a line that carries a row of a named list stays as long as the first rows of a reached collection do

#### Scenario: Only the list is named
- **WHEN** a turn holds the list's title and no value of a row
- **THEN** the line keeps the newest row

#### Scenario: A state that could not be read
- **WHEN** the row of a line could not be read
- **THEN** the line says so, whatever the turn names

#### Scenario: An older row is named
- **WHEN** a turn names a value that only older rows of a list hold
- **THEN** the line shows those rows and not the newest row

#### Scenario: The value is a key with hyphens
- **WHEN** a row holds a key such as `loft-boiler` and the turn says "loft boiler", or the other way round
- **THEN** the line shows that row

#### Scenario: More named rows than the line holds
- **WHEN** more than five rows hold a value that the turn names
- **THEN** the line shows the five newest of them and says how many there are

#### Scenario: An ask about something else
- **WHEN** a turn names neither a served collection nor anything in its row
- **THEN** the collection's line carries no row

#### Scenario: The list is named
- **WHEN** a turn holds the collection's whole title
- **THEN** its line carries the row

### Requirement: A recall reads the rows of a list only for a turn that names one
For a list that is kept in files, a recall SHALL decide and read rows for the list's line only when the turn holds a name
that stands in a row, SHALL then read only the files that hold it, and SHALL do neither for a caller from whom something
could be withheld. The names kept for that question SHALL follow the files as they are at the turn, SHALL be shown to
nobody, and SHALL end with the recall's time and a cap of their own.

#### Scenario: A turn that names nothing in a list
- **WHEN** a turn names no value of any row of the lists that a reply shows
- **THEN** no row of those lists is decided or read for the turn

#### Scenario: A row is written, changed or removed
- **WHEN** a row's file is written, changed or removed before a turn that names a value of it
- **THEN** that turn's line follows the files as they are now

#### Scenario: One row of a long list is named
- **WHEN** a turn names a value that one row holds, and that row is older than the hundred newest
- **THEN** the line shows that row, and no other row's file is read for the turn

#### Scenario: Something could be withheld from the caller
- **WHEN** such a caller's turn names a value that no row holds, one that a withheld row or a withheld link holds, or one
  that a row which the caller may read holds
- **THEN** the line is the same and the recall does the same reads for each of them, so its time tells none of them apart
- **AND** the line keeps the newest row that the caller may read if the turn holds the list's title, and otherwise no row

#### Scenario: The time ends first
- **WHEN** the lookup ends before it reaches a list
- **THEN** that list's line keeps its newest row if the turn holds the list's title, and otherwise says that its row
  could not be read in time

### Requirement: A list's row is dated by the field its schema declares
Where a collection's schema declares one date or date-time field, the row that states the collection SHALL be chosen by
that field. A row that no date field orders SHALL say that it is one row of the list.

#### Scenario: A date under the owner's own field name
- **WHEN** a schema's single date field has a name of the owner's choice
- **THEN** the line states the latest row by that field

#### Scenario: Rows without a date
- **WHEN** the rows have no date to order them
- **THEN** the line says that it is one row of the list

### Requirement: A profile that the message selected is kept before the rows of the day
In a cut reply the agenda's `today` and `overdue` rows SHALL give way to each whole profile that the message itself
selected, also at a named size: first their dates, then the rows. No found row, no first or second lead and no row marked
to raise SHALL give way to it. A profile that a working subject or one below it brought SHALL take no row. The agenda
SHALL count the rows that went, and `omitted` SHALL name it. Rules by which these rows outlive owed lines yield to this.

#### Scenario: A named size with a selected profile and rows of the day
- **WHEN** a reply of a named size cannot hold both the rows of the day and the selected profile
- **THEN** the reply holds the profile's lines and the counts of the day's rows

#### Scenario: The profile fits without the dates
- **WHEN** the selected profile fits beside every row of the day only when these rows give up their dates
- **THEN** the reply holds the profile's lines and every row of the day without its dates

#### Scenario: The profile fits only without a found row
- **WHEN** the reply holds rows found for the turn, and the selected profile fits only when one of them goes too
- **THEN** the found rows stay and the reply names the profile among what it lacks

#### Scenario: A row to raise beside a selected profile
- **WHEN** the agenda marks a row to raise, and the selected profile fits only without that row
- **THEN** the marked row stays

## REMOVED Requirements

### Requirement: A recall without room for what it found is a refusal
**Reason**: A person whose size was too small, or whose notices on earlier saves took it, got no memory at all.
**Migration**: "A recall is never refused for lack of room" takes its place. A caller that read the refusal's retry now gets
the answer itself, which can be longer than the size that it named.
