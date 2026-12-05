# Design

## Context

`records.import` streams a preserved Sources or Evidence file into a store collection through a mapping. A mapping names target fields and the source paths that fill them. A collection can save named mappings under `imports` in its manifest, so a newer export of the same kind imports by name.

Two facts shape this change:

1. **An import replaces the whole row.** Each import batch goes through the store's bulk upsert. For a row whose natural key is already held, bulk upsert writes the file's values in place of the stored values. A field that the mapping does not name is lost. Before that, the import validates each file row as a whole new row, so a mapping that does not name a required field has every row refused. Bulk upsert's own contract asks for wholesale replacement, and a derived collection's rebuild depends on it. An import job has no such need.
2. **Adoption fences data files.** Adoption files a text original of up to 4 MiB (`adoption_plan.INLINE_TEXT_MAX_BYTES`) as a Markdown Source page. The original sits after a `## Capture` heading, between two fence lines. `source_coverage.fenced_capture` already returns that text exactly. The importer reads the page's own bytes instead, and a JSON, CSV or TSV parser cannot read a Markdown page.

## Goals and non-goals

Goals:

- A refresh through a saved mapping never loses the value of a field that the mapping does not name.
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
- A named field that the file row lacks stays cleared. A `source_type` branch depends on this: a field whose source holds another type in a newer export must not keep a stale value.
- A declared `sources` link list becomes the union of the stored links and this file's link, stored links first.
- The merged row is validated as an update is: the fields that the file supplies take the full check, and kept fields are checked as stored.

No row of the file can hold a required field that the mapping does not name. The import's own preparation therefore lets that field be absent, and the merged row takes the required check. A stored row always holds its required fields, so a row that matches a current row passes. A row that matches none is a new row, and it is refused with `SCHEMA_REQUIRED_FIELD` naming the field, as before. Preview reads which of a batch's keys the collection holds and counts each row the same way, so its `would_match_stored` and `would_reject` agree with the job.

A retracted row is not a stored row. Its revival takes the file's row alone, as today.

The merge happens after the import's own preparation, so the import log is unchanged. An export member's log still hashes the row that the file supplies.

A merged row equal to the stored row is `unchanged`, so a repeated import of the same rows writes nothing.

A field that a person drops from a saved mapping keeps its last imported value, because the mapping no longer names it. A person clears it with `edit_record`.

### 2. The importer reads the original behind a Source page

When `source_ref` names a preserved Markdown page whose text ends in a fenced original, the importer reads that original. The test is structural: the page parses with `fenced_capture`, the same parser that adoption's own readers use. It applies to every format, so an adopted CSV, JSON or Markdown original imports as the file it was.

Authorization stays on the page, and every check proves the page as it is now. Egress classifies a Markdown page from its current bytes, and a policy with scopes releases the page only under the digest of those bytes. So preview, start, status, continue, cancel and each batch pass no digest for a fenced job, and the release check hashes the page afresh. The original's digest is the job's identity and is never offered as the page's. A login that may no longer read the page loses the job at its next batch, and it sees no job until the page is shared with it again.

The job binds the SHA-256 and size of the original, not of the page. Adoption and later writes add back-references to the page's front matter, which changes its bytes. A job bound to the page would pause at its next batch. Each batch re-reads the page, takes the fenced text again and checks it against the bound digest. A changed original pauses the job, as a changed file does today.

The page must fit in the original's limit plus 1 MiB for its own lines. A larger page, and every other file, is read as before. A job bound before this release keeps reading the page's bytes.

## What is left out, and what it costs a person

- **A person's value in a field that the mapping names.** The next import overwrites it with the file's value, or clears it when the file's row has none. Only fields outside the mapping are kept. A person who corrects such a field must correct it again after each refresh, or drop the field from the mapping.
- **Older values from another file.** After only one of two files is refreshed, the fields that the other file fills keep their older values. Nothing marks them as older.
- **`sources` is a history.** It lists every file that has stated the row, not only the files that state it now. A row refreshed weekly gains about 52 links a year.
- **Rows missing from a newer export.** A row that a newer export drops still looks live in the collection.
- **Joins across files.** A table whose rows need a value from another file still needs the agent's own join.
- **Cloud cells.** They have no collection store yet (`collection_store/admission.py`), and import refuses without one (`record_memory.py`). Until a cell has a store, its people get none of this.

## Running and maintenance cost

The merge adds one dictionary merge per restated row. Preview already read the stored keys of each batch in one bounded query; it now returns the keys instead of their count. A fenced job re-reads its page once per batch. The change adds no model call, timer, table or service per tenant.
