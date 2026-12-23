## ADDED Requirements

### Requirement: Rows stay writable and searchable while the stored checkpoint stands still

A whole-catalogue pass SHALL leave the serving catalogue in use until it publishes, and bounded row writes to it SHALL continue whenever the publication barrier is free. Ordinary recall SHALL serve a committed row also when the stored checkpoint is older than that row. Filing SHALL try to write the row of each page that it filed itself, before it leaves the page to the repair worker.

#### Scenario: A page is filed while the whole catalogue is built again

- **WHEN** an import files a page while a whole-catalogue pass runs and the stored checkpoint does not move
- **THEN** a search for a word that only that page holds returns it before the pass ends
- **AND** the page is still found after the pass, whether the pass published or declined

### Requirement: A row that filing could not write is retried without a later save

When filing cannot write the row of a page, the derived worker in that process SHALL try to write it before each pass until it succeeds. A page whose file is gone stays owed until the next duplicate lookup drops it. The retry SHALL NOT wait for another save, the end of a whole-catalogue pass, or the page's turn in the derived queue. Its wait for the publication barrier SHALL be short, end when the worker is told to stop, and SHALL NOT hold the vault's mutation boundary or take time from the pass.

#### Scenario: The last batch of an import misses the write barrier

- **WHEN** the last batch of an import cannot get the publication barrier in time, and no save follows
- **THEN** a later pass of the derived worker writes the rows of that batch, also while a whole-catalogue pass still runs

#### Scenario: Nothing is owed

- **WHEN** a pass starts and filing owes no row
- **THEN** the retry opens no page and takes no barrier

#### Scenario: The worker is told to stop while it waits

- **WHEN** the retry waits for the publication barrier and the worker is told to stop
- **THEN** the wait ends without the barrier, and the worker starts no pass

### Requirement: Filing brings the row of each page that it writes up to date

Filing SHALL compare the file of each page that it wrote with the content hash of the page's row, and SHALL write the row when they differ. This SHALL include a Source that filing writes again for a second path, a draft note or a transcript. An equal payload hash SHALL NOT count as proof that the row is current. The row writes and duplicate lookups of one `file` call SHALL share one bounded wait for the index.

#### Scenario: A second copy of an original is filed later

- **WHEN** a later `file` call files a second copy of an original, such as an image, whose Source is found by its words, and the Source gains the second path
- **THEN** the word index holds the Source's new content hash when the call ends or after the next retry
- **AND** a search for its words returns the Source while its saves still wait

#### Scenario: An import makes a draft note

- **WHEN** a `file` call makes a draft note from a file, and names the note in the filed Source
- **THEN** the word index holds the new content hash of the note and of the Source when the call ends or after the next retry
- **AND** a search for their words returns both while their saves still wait

#### Scenario: The index is busy during a whole call

- **WHEN** the index stays busy while one `file` call files several batches
- **THEN** the call waits for it once, up to the shared limit, and not once for each batch
- **AND** the rows that it could not write stay owed to a later retry
