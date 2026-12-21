## ADDED Requirements

### Requirement: Recall serves the saved views and units of the rows it serves

When recall serves Records rows, in the `records` block or a `subject_records` ledger, the entry and the hook's line SHALL carry the unit of each value served and at most five saved views that run and whose statement the caller is shown, each with its description and the `query_records` call that runs it. `views_left` SHALL count the rest, and the summary SHALL tell the agent to run a view rather than compute its figure again. No view SHALL be named while governed SQL is off.

#### Scenario: A later session asks for a saved figure
- **WHEN** a turn names a collection that holds the saved view `yield` and a field `flour` in `gram`
- **THEN** recall serves its rows with `units` giving `flour` the symbol `g`, and `yield` with its description and the call that runs it

#### Scenario: A view reads a collection withheld from the caller
- **WHEN** recall serves the host's rows to a caller from whom a collection that the view `fed` reads is withheld
- **THEN** the entry does not name `fed`, since that caller is not shown its statement

#### Scenario: A view that no longer runs
- **WHEN** the view `fed` reads a collection that was deleted after the save
- **THEN** recall does not name `fed` or count it, since its run is refused as stale

#### Scenario: A ledger's sums
- **WHEN** recall serves a ledger whose measure `amount` declares unit `hour`
- **THEN** the sums read in `h`, and the entry's `units` give `amount` the symbol `h`

### Requirement: Saved views never crowd rows out of recall

Recall SHALL place every listed entry's rows, fields and a ledger's newest rows first, as it would with no saved view, beside `views_left`, the count of the entry's saved views. An entry's saved views SHALL then take only the room those rows left, in lead order: their fullest form that fits, else without descriptions, else each view's name with the first view's call, else the count alone.

#### Scenario: Five long descriptions beside two rows
- **WHEN** a turn names a collection with two rows and five saved views whose descriptions run to 200 characters, and the room holds the rows and a smaller form of the views
- **THEN** recall serves both rows, and names all five views with the first view's call

#### Scenario: No room beside the rows
- **WHEN** the `records` block's room holds that collection's rows but no form of its views
- **THEN** recall serves the same rows it serves with no saved view, names no view, and gives `views_left` as 5

#### Scenario: No room for the rows' header
- **WHEN** the room holds no form of a collection's entry but its stub
- **THEN** the stub gives `views_left`, and the hook's line says "1 saved view not shown"

#### Scenario: Several collections
- **WHEN** a turn names three collections that each hold one saved view, and the room is tight
- **THEN** each collection gets the rows it gets with no saved view and counts its view, and only room left over names views

#### Scenario: A ledger with two entries
- **WHEN** a turn names two people in a ledger whose collection holds five saved views
- **THEN** both entries serve the newest rows they serve with no saved view
