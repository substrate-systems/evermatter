## ADDED Requirements

### Requirement: Recall serves the saved views and units of the rows it serves

When recall serves Records rows, in the `records` block or a `subject_records` ledger, the entry and the hook's line SHALL carry the unit of each value served and at most five saved views whose statement the caller is shown, each with its description and the `query_records` call that runs it. `views_left` SHALL count the rest, and the summary SHALL tell the agent to run a view rather than compute its figure again. No view SHALL be named while governed SQL is off.

#### Scenario: A later session asks for a saved figure
- **WHEN** a turn names a collection that holds the saved view `yield` and a field `flour` in `gram`
- **THEN** recall serves its rows with `units` giving `flour` the symbol `g`, and `yield` with its description and the call that runs it

#### Scenario: A view reads a collection withheld from the caller
- **WHEN** recall serves the host's rows to a caller from whom a collection that the view `fed` reads is withheld
- **THEN** the entry does not name `fed`, since that caller is not shown its statement

#### Scenario: A ledger's sums
- **WHEN** recall serves a ledger whose measure `amount` declares unit `hour`
- **THEN** the sums read in `h`, and the entry's `units` give `amount` the symbol `h`

### Requirement: Saved views never crowd rows out of recall

When a recall entry that names saved views does not fit its room, recall SHALL drop the views' descriptions first, then every call except the first view's, and only then a row, a field or a ledger's newest rows. Every form, down to a header with no row, SHALL name each listed view, keep the first view's call and count the rest.

#### Scenario: Five long descriptions beside two rows
- **WHEN** a turn names a collection with two rows and five saved views whose descriptions run to 200 characters, and its entry cannot hold them all
- **THEN** recall serves both rows, names all five views and keeps the first view's call

#### Scenario: No room for a row
- **WHEN** the `records` block's room cannot hold one row of that collection
- **THEN** recall serves a header that names all five views and gives the call that runs the first

#### Scenario: A ledger short of room
- **WHEN** a ledger entry with five such views does not fit beside its newest rows
- **THEN** recall serves the sums and the newest rows, and names all five views with the first view's call
