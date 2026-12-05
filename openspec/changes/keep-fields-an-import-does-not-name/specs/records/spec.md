## ADDED Requirements

### Requirement: An import changes only the fields its mapping names

For a file row whose natural key a current row holds, an import job into a collection that is not derived SHALL write only the fields its mapping names: its `fields` and `time` targets. It SHALL keep the stored value of every other declared field, and SHALL clear a named field that the file row lacks. It SHALL validate the merged row as an update is validated. A merged row equal to the stored row SHALL be `unchanged` and SHALL write nothing.

#### Scenario: A person's own field survives a refresh

- **WHEN** a collection imported a file through a saved mapping, a person then set `note` on a row, and a newer file imports through the same saved mapping
- **THEN** the row holds the newer file's values for every field the mapping names and keeps the person's `note`

#### Scenario: A named field that the newer file lacks is cleared

- **WHEN** a mapping names `room` and a newer file's row has no value at the path that fills `room`
- **THEN** the row no longer holds `room`

#### Scenario: Restating the same rows writes nothing

- **WHEN** an import restates every stored row with the values they already hold, from a new file
- **THEN** every row is `unchanged`, `restated_existing` counts each of them, and no row transaction is written

### Requirement: An import keeps a log entry's note and drops a replaced instant's offset

An import into a log collection SHALL keep the note in a stored entry's heading, unless the mapping names the note's field. When an import changes a datetime field to another moment, it SHALL NOT keep the stored value of the offset field that the datetime field declares, unless the mapping names that field.

#### Scenario: A note in a log entry's heading

- **WHEN** a person wrote a note in the heading of an imported log entry and a newer file restates the entry
- **THEN** the entry holds the newer values and the note

#### Scenario: The same start time again

- **WHEN** the same mapping restates the start time that the row holds
- **THEN** the row keeps its offset

#### Scenario: A new start time without an offset

- **WHEN** a row holds a start time with the offset `+09:00` and a mapping that names only the start time imports a new one
- **THEN** the row holds the new start time and no offset

### Requirement: A required field that a mapping does not name comes from the stored row

An import job SHALL check a required field that its mapping does not name on the merged row. A file row that matches no current row SHALL be refused with `SCHEMA_REQUIRED_FIELD` naming a required field that it lacks. Preview SHALL count such a row as the job does.

#### Scenario: A mapping that does not name a required field updates the rows that hold it

- **WHEN** `name` is required, mapping A fills `name`, mapping B does not name it, and B's file holds a row for a key that A imported and a row for a key that no row holds
- **THEN** preview and the job both count the first row as matching a stored row and reject the second with `SCHEMA_REQUIRED_FIELD` at `name`, and the stored row holds A's `name` and B's fields

### Requirement: An import adds its source to a row it changes and revives a row afresh

Where a collection declares a `sources` list of links, an import that changes a row SHALL add its source's link after the stored links. An import that changes nothing else in a row SHALL NOT change its `sources`. A retracted row SHALL give no stored value to its revival.

#### Scenario: Two mappings that share a key fill one row

- **WHEN** mapping A fills `name` and `credits` and mapping B fills `kind` and `hours` for the same natural key, and B imports after A
- **THEN** the row holds all four fields, and its `sources` list holds the links of both files

#### Scenario: A retracted row revives from the file alone

- **WHEN** a row was retracted after a person set `note` on it, and a file restates its natural key
- **THEN** the revived row holds the file's values only

### Requirement: Derived collections and bulk upsert keep replacing rows

A derived collection's import and a direct `bulk_upsert` SHALL keep replacing a restated row's values wholesale. An export member's import log SHALL hash the row that the file supplies, not a merged row.

#### Scenario: A derived collection still replaces

- **WHEN** an export member imports into a derived collection over rows an earlier member wrote
- **THEN** each restated row holds the newer member's values only, and the import log's digest is the one the member's rows produce

### Requirement: An import reads the original that a Source page fences

When `source_ref` names a preserved Markdown page that holds a fenced original as adoption writes it, `records.import` preview and start SHALL read the exact fenced text instead of the page's bytes, for every format. A page without a fenced original, a page larger than the adoption text limit plus 1 MiB, and every other file SHALL be read as before.

#### Scenario: An adopted JSON file imports from its Source page

- **WHEN** adoption filed a JSON export as a Source page and an agent previews and starts an import with that page as `source_ref`
- **THEN** the preview reads the export's rows, the job imports them, and the job's bound digest equals the page's `original_sha256`

#### Scenario: Awkward text comes back exactly

- **WHEN** the fenced original holds its own code fences, has no final line break and holds non-ASCII text
- **THEN** the import reads every row, with the same values a file holding the original bytes gives

#### Scenario: A file-backed Source reads as before

- **WHEN** `source_ref` names a preserved JSON, CSV or Markdown file that is not a fenced Source page
- **THEN** the import reads and binds that file's bytes, as before this change

### Requirement: An import of a fenced original proves the page as it is now

Every release check of an import that reads a fenced original, at preview, start, status, continue, cancel and each batch, SHALL prove the Source page as it is now. It SHALL NOT offer the original's digest as the page's.

#### Scenario: Only a login that may read the page runs the job

- **WHEN** a policy with scopes shares the Source page with a login, the login starts an import from the page, a note then cites the page, and the page stops being shared with the login between two batches
- **THEN** start, status, continue and cancel work while the page is shared; while it is not, the next batch pauses the job, start is refused as an unknown source, and status, continue and cancel are refused as an unknown job

### Requirement: An import job binds the fenced original

A job that reads a fenced original SHALL bind its SHA-256 and byte count. Each batch SHALL re-read the page and SHALL pause the job as a changed source when the fenced text no longer matches. A change to the page outside the fence SHALL NOT pause the job. A job bound before this release SHALL read its source as it was bound.

#### Scenario: A back-reference does not stop the job

- **WHEN** the page's front matter changes between preview and start, and again between two batches
- **THEN** the job starts, keeps running and completes with every row

#### Scenario: An edited original pauses the job

- **WHEN** the text inside the fence changes while a job bound to it is running
- **THEN** the job's next batch pauses it as a changed source, and no row of the changed text is written
