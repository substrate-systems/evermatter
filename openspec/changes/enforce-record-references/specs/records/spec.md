## MODIFIED Requirements

### Requirement: Import work holds the write boundary briefly and status stays available
An import batch of new rows SHALL take a number of store `execute` calls bounded by the tables it writes, not by its rows. Its fetched rows SHALL be a fixed number plus at most one per row written, and one more per distinct value that the batch adds to an enforced reference. A batch that updates or restates existing rows is outside this bound. An import batch on a store collection SHALL close at its row and byte limits, or once reading its rows has taken the documented read budget, measured before the batch takes the vault mutation boundary. Between batches it SHALL end its hold for a waiting interactive writer.

Import `status` SHALL answer from a read snapshot without waiting for the collection store thread. It SHALL report:

- `phase` and the current batch;
- per-phase timings;
- the boundary wait and hold of the last and the longest batch;
- rows per second;
- an ETA once two batches give a rate;
- whether the job can be resumed and cancelled.

#### Scenario: A batch of new rows
- **WHEN** an import commits a batch of 500 new rows into a summary collection that declares no references
- **THEN** the batch takes fewer `execute` calls than it has rows, and its fetched rows are at most the rows written plus a fixed number, as the benchmark records in `executes` and `rows_fetched`

#### Scenario: An unrelated write during an import
- **WHEN** a 4,795-row import runs while background passes that yield to foreground requests keep the process busy, and the agent saves an unrelated note
- **THEN** the note commits without `MUTATION_BUSY`, and no import batch holds the boundary longer than the load target's bound for a single hold, except the first batch after the process starts

#### Scenario: Status during a batch
- **WHEN** a caller asks for status while a batch is running
- **THEN** status answers within 250 ms with the job's phase, counts and timings, and is never refused `COLLECTION_STORE_BUSY`
