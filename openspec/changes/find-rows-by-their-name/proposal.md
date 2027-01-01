# Find a Records row by its name

## Why

A person asks about a thing by its name, and memory holds a row with exactly that name. Recall does not find it, because it never compares the turn with rows: it serves rows only of a collection that the turn reached in another way. The exact-title lookup of `query_records` does not find it either, unless the collection's manifest declares `title_lookup` with an index. Few collections do, so the lookup answers "no matching rows" for a title that is stored. The person is then told that memory holds nothing.

The open change `find-words-inside-records` looks for any uncommon word of the turn in any short value. Its switch stays off, because it brought unrelated rows into too many ordinary messages. A row's whole name is much stronger evidence than one of its words.

## What Changes

- A derived index holds the names of Records rows. It is a file of its own, and a short pass after a commit keeps it current. It needs no declaration in a manifest.
- Recall finds each row whose whole name stands in the turn, and serves it in the `records` block before rows that are only new.
- For the unrestricted owner, `query_records` with a title answers from this index in every collection that it covers, declared or not. Letter case, spacing, accents and apostrophes do not matter.
- A lookup that could not check a collection says so, and never words that as "no such row".
- The setting `EVERMATTER_RECALL_ROW_NAMES` is on by default. `off` gives today's recall and title lookup.
- The second release of `fold-record-title-lookup` is not built, and that change is closed. It would add an index to each declared collection and still find nothing in one without a declaration.

## Capabilities

### Modified Capabilities

- `context-activation`: recall reaches a row by its whole name.
- `records`: exact-title lookup covers collections without a declaration.

## Impact

One new module keeps the index. `records_digest` and `records_rows` serve its finds, and `title_lookup` reads it. No stored row, manifest or tool schema changes. An older release ignores the file.

The Rust engine reads the same file for recall. It hands a recall that may hold a name to Python. It answers most title lookups of the unrestricted owner whose reply fits one page, and hands over the others, as design 6 lists them. Everything else stays in the engine.

What closing `fold-record-title-lookup` gives up: restricted callers keep the title lookup that compares letter case. The code that its first release merged is unused, and leaves in a pull request of its own (task 4.2). Its rule kept "Strasse" and "Straße" apart. The new one finds both and shows each title as stored, the one typed first.

What still misses, and is out of scope:

- a name in another inflection or language, or a shortened name ("Lantern" for "The Lantern's Hour");
- a name of one word, or of common words only, that the turn writes in another way than the row, or that opens a longer sentence. The title lookup finds it, and the reply names it when recall found nothing else;
- names of more than eight words in recall, and names inside long text;
- collections kept in files or derived from other data, and recall for restricted callers.
