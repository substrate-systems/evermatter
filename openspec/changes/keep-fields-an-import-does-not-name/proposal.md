# Proposal

## Why

People save exports as files: a library loan list, a club's fixture list. A Records collection can save a named mapping for such a file, so that a newer export imports by that name. Two gaps make that refresh unsafe or impossible.

A refresh erases data. An import replaces the whole stored row with the row that the file supplies. Two cases lose data without a warning:

- A person sets their own field on an imported row, such as a note or a status. The next import of a newer export clears it.
- Two exports describe the same rows with different fields. The second import clears the fields that the first one filled. When the second mapping does not name a required field, every one of its rows is refused.

Adopted data files do not import. Adoption files a JSON or CSV file of up to 4 MiB as fenced text inside a Markdown Source page. The importer reads that page's own bytes, which no import format can parse.

## What Changes

- An import job changes only the fields its mapping names. A stored row keeps every other declared field, and a log entry keeps the note in its heading. A named field that the file row lacks is still cleared. When an instant changes, the stored offset that belonged to the old one is dropped. When that changes the row, its `sources` list gains the new file's link. A file that changes nothing in a row writes nothing. A retracted row gives nothing to its revival.
- A required field that the mapping does not name is checked on the merged row. A file row that matches no stored row must supply it, as any new row must. Preview counts such a row as the job does.
- A derived collection and `bulk_upsert` keep their wholesale replacement.
- The importer reads the exact original that a Source page holds as fenced text, in every format. The job binds the original's SHA-256, so a later back-reference on the page does not stop it. Every release check proves the page as it is now. Every other file reads as before.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `records`: an import keeps the fields its mapping does not name, and reads the original behind a Source page.

## Impact

The change touches `records.py`, `collection_store/bulk_inputs.py` and `collection_store/importer.py`. It changes no store schema. It changes how existing saved imports behave, so it ships alone. It adds no model call, timer, table or service per tenant. Cloud cells get it when they get a collection store.
