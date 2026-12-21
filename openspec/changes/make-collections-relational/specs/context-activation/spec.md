## ADDED Requirements

### Requirement: Recall serves the saved views and units of the rows it serves

When recall serves Records rows, in the `records` block or a `subject_records` ledger, the entry and the hook's line SHALL carry the unit of each value served and each saved view the caller can run, with its description and the `query_records` call that runs it, and SHALL tell the agent to run a view rather than compute its figure again. A view whose statement the caller may not see SHALL NOT be named, nor any view while governed SQL is off.

#### Scenario: A later session asks for a saved figure
- **WHEN** a turn names a collection that holds the saved view `yield` and a field `flour` in `gram`
- **THEN** recall serves its rows with `units` giving `flour` the symbol `g`, and `yield` with its description and the call that runs it

#### Scenario: A view reads a collection withheld from the caller
- **WHEN** recall serves the host's rows to a caller from whom a collection that the view `fed` reads is withheld
- **THEN** the entry does not name `fed`, since a run of it answers as an unknown view

#### Scenario: A ledger's sums
- **WHEN** recall serves a ledger whose measure `amount` declares unit `hour`
- **THEN** the sums read in `h`, and the entry's `units` give `amount` the symbol `h`
