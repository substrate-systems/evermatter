# Find a Records row by its name

## Why

A person asks about a thing by its name, and memory holds a row with exactly that name. Recall does not find it, because it never compares the turn with rows: it serves rows only of a collection that the turn reached in another way. The exact-title lookup of `query_records` does not find it either, unless the collection's manifest declares `title_lookup` with an index. Few collections do, so the lookup answers "no matching rows" for a title that is stored. The person is then told that memory holds nothing.

The open change `find-words-inside-records` looks for any uncommon word of the turn in any short value. Its switch stays off, because it brought unrelated rows into too many ordinary messages. A row's whole name is much stronger evidence than one of its words.

## What Changes

- A derived index holds the name of each Records row. It is a table in the existing word index file, and the same pass keeps it current. It needs no declaration in a manifest.
- Recall finds each row whose whole name stands in the turn, and serves it in the `records` block before the newest rows.
- `query_records` with a title also answers from this index for the unrestricted owner, for every collection it covers. Letter case, spacing and apostrophes do not matter.
- A lookup that could not check a collection says so, and never words that as "no such row".
- The setting `EVERMATTER_RECALL_ROW_NAMES` is on by default. `off` gives today's recall and title lookup.
- The second release of `fold-record-title-lookup` is not built. It would give the title lookup one more index in each declared collection, and still nothing to a collection without a declaration. That change is closed, and its rule on case and spacing moves here.

## Capabilities

### Modified Capabilities

- `context-activation`: recall reaches a row by its whole name.
- `records`: exact-title lookup covers collections without a declaration.

## Impact

`record_word_index` gets the table, `records_digest` and `records_rows` serve its finds, and `title_lookup` reads it. No stored row, manifest or tool schema changes. An older release ignores the table.

The Rust engine reads the same table. When a name of the turn stands in it, the engine hands that recall to Python, which serves the rows. All other recalls stay in the engine.

Out of scope: names in another inflection or language, names inside long text, collections kept in files, and lookups for restricted callers, who keep today's answers.
