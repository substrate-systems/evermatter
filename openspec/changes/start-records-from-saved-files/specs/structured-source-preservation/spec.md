## ADDED Requirements

### Requirement: A save reply names the file's tables

The reply of every save that stores a JSON, CSV or TSV file SHALL list at most 20 of its tables with their row paths and row counts, largest first, and say how many more there are. A table SHALL be an array of two or more objects that an import row path can name, or the rows of a CSV or TSV file. The server SHALL find tables by structure and SHALL NOT read a key name or a value as a word. The dataset card SHALL NOT show the paths of nested tables.

#### Scenario: A nested export names its tables

- **WHEN** an agent saves a JSON file with 4 venues under `liste` and 18 fixtures under `season.games`
- **THEN** the reply lists `season.games[]` with 18 rows and `liste[]` with 4 rows, and the card is the one that the server writes today

#### Scenario: A list of plain values is not a table

- **WHEN** a JSON file holds an array of strings
- **THEN** the reply lists no table

### Requirement: A named table carries the call that looks at it

Each listed table SHALL carry the ready import preview call when the vault has a collection store, the format can be imported and the caller may preview. Then the reply's text SHALL lead with which tables to keep under the effective `proactive_capture`. A file too large for the save to inspect SHALL carry the preview call for the file and say that its tables were not listed and, for JSON, up to which size a preview lists them. A file that cannot be inspected SHALL NOT fail its save.

#### Scenario: A vault without a collection store

- **WHEN** the vault has no collection store
- **THEN** the reply names the tables and carries no preview call

#### Scenario: Silent capture

- **WHEN** an agent saves a CSV export under silent capture in a vault with a collection store
- **THEN** the reply's text leads with keeping each table the person will likely ask about or refresh without asking, and with leaving lookup lists and settings alone

#### Scenario: A large file

- **WHEN** an agent saves a JSON file that is over the inspection limit
- **THEN** the save succeeds, and its reply says that the tables were not listed, carries the preview call and states the size up to which a preview lists a JSON file's tables

### Requirement: A text save names a pasted table

A Source save of text whose whole content is JSON holding tables, or CSV with a header and at least two rows of the same two or more fields, SHALL name its tables and the row count of the largest. Where the caller may preview, its text SHALL lead with the capture rule and name the save that keeps the same text as a file. Other text SHALL get no table.

#### Scenario: A pasted CSV

- **WHEN** an agent saves as a Source the text of a CSV export with a header and 12 rows, in a vault with a collection store
- **THEN** the reply names a table of 12 rows, leads with the capture rule and names the evidence save that keeps the same text as a file

#### Scenario: Prose with commas

- **WHEN** an agent saves as a Source two lines of prose that each hold a comma
- **THEN** the reply names no table

### Requirement: A finished filing run names the tables of its files

The finished reply of `imports.file` SHALL list the tables of the JSON, CSV and TSV files that it filed, from at most 8 MiB read in filing order and for at most 20 files, with the number of files that it did not check.

#### Scenario: A large filing run

- **WHEN** a filing run files 60 data files and the first 25 of them reach 8 MiB
- **THEN** the reply lists the tables of at most 20 files and says that 35 files were not checked
