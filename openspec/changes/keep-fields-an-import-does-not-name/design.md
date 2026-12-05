# Design

## Context

`records.import` streams a preserved Sources or Evidence file into a store collection through a mapping. A mapping names target fields and the source paths that fill them. A collection can save named mappings under `imports` in its manifest, so a newer export of the same kind imports by name.

Two facts shape this change:

1. **An import replaces the whole row.** Each import batch goes through the store's bulk upsert. For a row whose natural key is already held, bulk upsert writes the file's values in place of the stored values. A field that the mapping does not name is lost. Before that, the import validates each file row as a whole new row, so a mapping that does not name a required field has every row refused. Bulk upsert's own contract asks for wholesale replacement, and a derived collection's rebuild depends on it. An import job has no such need.
2. **Adoption fences data files.** Adoption files a text original, such as a JSON or CSV file, of up to 4 MiB (`adoption_plan.INLINE_TEXT_MAX_BYTES`) as a Markdown Source page. The original sits after a `## Capture` heading, between two fence lines. `source_coverage.fenced_capture` already returns that text exactly. The importer reads the page's own bytes instead, and a JSON or CSV parser cannot read a Markdown page.

## Goals and non-goals

Goals:

- A refresh through a saved mapping never loses the value of a field that the mapping does not name, except an offset whose instant it replaces (decision 1).
- Two mappings that share a key fill one row, also when only one of them names a required field.
- A data file that adoption filed imports from its Source page, under every sharing policy.

Non-goals:

- Keeping a value that a person typed into a field that the mapping names. The file decides those fields.
- A join across files, or the detection of a row that a newer export dropped.

## Decisions

### 1. An import changes only the fields its mapping names

The merge runs in `bulk_inputs.prepare`, after `_current` has read each touched row, for import jobs only. A direct `bulk_upsert` passes no import settlement, so it keeps replacement. A derived collection's batch takes its own path (`importer._derived_batch`), so it keeps replacement too.

For each file row whose key a current row holds:

- The stored values of declared fields that the mapping does not name are kept. The mapping names its `fields` targets and its `time` targets (`instant`, `offset`, `local_date`, `local_datetime`).
- In a log collection the note in an entry's heading is such a field, also when the collection does not declare it. A mapping can name the note only when the field is declared, and then the file states it.
- When a named instant changes to another moment, the offset field that it declares is not kept, unless the mapping names it too. An instant and its offset state one time. The old offset under a new instant would put the row on a wrong day, and nothing would flag it. Without an offset the row is flagged, as a new row from the same file is. An unchanged instant keeps its offset.
- A named field that the file row lacks stays cleared. A `source_type` branch depends on this: a field whose source holds another type in a newer export must not keep a stale value.
- When the row changes, a declared `sources` link list gains this file's link after the stored links. When the file states what the row already holds, the row keeps its list and nothing is written. Otherwise each refresh would write every row again only to add a link.
- The merged row is validated as an update is: the fields that the file supplies take the full check, and kept fields are checked as stored.

No row of the file can hold a required field that the mapping does not name. The import's own preparation therefore lets that field be absent, and the merged row takes the required check. A stored row always holds its required fields, so a row that matches a current row passes. A row that matches none is a new row, and it is refused with `SCHEMA_REQUIRED_FIELD` naming the field, as before. Preview reads which of a batch's keys the collection holds and counts such a row the same way. It does not merge, so it cannot see that a kept value has become invalid, for example after its sensitivity class left the registry. The job refuses such a row, and under the default `on_invalid: stop` it stops there.

A retracted row is not a stored row. Its revival takes the file's row alone, as today.

The merge happens after the import's own preparation, so the import log is unchanged. An export member's log still hashes the row that the file supplies.

A merged row equal to the stored row is `unchanged`. So a repeated import of the same rows writes nothing, also from a new file.

A job that was running when the service was upgraded replaced rows in its earlier batches and merges rows in its later ones.

A field that a person drops from a saved mapping keeps its last imported value, because the mapping no longer names it. A person clears it with `edit_record`.

### 2. The importer reads the original behind a Source page

When `source_ref` names a preserved Markdown page whose text ends in a fenced original, the importer reads that original. The test is structural: the page parses with `fenced_capture`, the same parser that adoption's own readers use. It applies to every format, so an adopted CSV, JSON or Markdown original imports as the file it was.

Authorization stays on the page, and every check proves the page as it is now. Egress classifies a Markdown page from its current bytes, and a policy with scopes releases the page only under the digest of those bytes. So preview, start, status, continue, cancel and each batch pass no digest for a fenced job, and the release check hashes the page afresh. The original's digest is the job's identity and is never offered as the page's. A login that may no longer read the page loses the job at its next batch, and it sees no job until the page is shared with it again.

The job binds the SHA-256 and size of the original, not of the page. Adoption and later writes add back-references to the page's front matter, which changes its bytes. A job bound to the page would pause at its next batch. Each batch re-reads the page, takes the fenced text again and checks it against the bound digest. A changed original pauses the job, as a changed file does today.

The page must fit in the original's limit plus 1 MiB for its own lines. A larger page, and every other file, is read as before. A job bound before this release keeps reading the page's bytes.

## What is left out, and what it costs a person

- **A person's value in a field that the mapping names.** The next import overwrites it with the file's value, or clears it when the file's row has none. Only fields outside the mapping are kept. A person who corrects such a field must correct it again after each refresh, or drop the field from the mapping.
- **A column that the export renamed or dropped.** The mapping still names it, so the next import clears that field in every row. Preview lists the path as absent. The start does not refuse, because exports also leave out a column that is empty.
- **TSV files.** The importer has no TSV format, so an adopted TSV file still does not import.
- **Older values from another file.** After only one of two files is refreshed, the fields that the other file fills keep their older values. Nothing marks them as older.
- **`sources` is a history of changes.** It lists every file that changed the row, not only the files that state it now, and not a file that only repeated it. A row that every weekly export changes gains about 52 links a year, and each version of the row holds the whole list.
- **Days and offsets that depend on an instant.** A mapping that names only an instant leaves a stored local date as it was. When two datetime fields declare one offset field, a change of either drops it.
- **Rows missing from a newer export.** A row that a newer export drops still looks live in the collection.
- **Joins across files.** A table whose rows need a value from another file still needs the agent's own join.
- **Cloud cells.** They have no collection store yet (`collection_store/admission.py`), and import refuses without one (`record_memory.py`). Until a cell has a store, its people get none of this.

## Running and maintenance cost

The merge adds one dictionary merge per restated row. Preview already read the stored keys of each batch in one bounded query; it now returns the keys instead of their count. A fenced job reads its page, at most 5 MiB, a few times in each batch, where other jobs read only the batch's part of the file. The change adds no model call, timer, table or service per tenant.
