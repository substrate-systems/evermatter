## ADDED Requirements

### Requirement: Rows stay writable and searchable while the stored checkpoint stands still

A whole-catalogue pass SHALL leave the serving catalogue in use until it publishes, and bounded row writes to it SHALL continue whenever the publication barrier is free. Ordinary recall SHALL serve a committed row also when the stored checkpoint is older than that row. Filing SHALL try to write the row of each page that it filed itself, before it leaves the page to the repair worker.

#### Scenario: A page is filed while the whole catalogue is built again

- **WHEN** an import files a page while a whole-catalogue pass runs and the stored checkpoint does not move
- **THEN** a search for a word that only that page holds returns it before the pass ends
- **AND** the page is still found after the pass, whether the pass published or declined

### Requirement: A row that filing could not write is retried without a later save

When filing cannot write the row of a page that it filed, each pass of the derived worker in that process SHALL try to write the owed row, until it succeeds or the page is gone. The retry SHALL NOT wait for another save, for the end of a whole-catalogue pass, or for the page's own turn in the derived queue. It SHALL NOT hold the vault's mutation boundary while it waits for the publication barrier.

#### Scenario: The last batch of an import misses the write barrier

- **WHEN** the last batch of an import cannot get the publication barrier in time, and no save follows
- **THEN** a later pass of the derived worker writes the rows of that batch, also while a whole-catalogue pass still runs

#### Scenario: Nothing is owed

- **WHEN** a pass starts and filing owes no row
- **THEN** the retry opens no page and takes no barrier
