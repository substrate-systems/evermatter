# Design

## Context

`records_digest` builds the `records` block. Reach comes from the packet: a resolved title or alias, a claims match, a method, a link. `records_rows.read_store` then reads the newest rows by a date. Without a usable date index it scans at most `records_scan_rows` rows, else the entry says that the collection is too large. No step reads row text for the turn.

What exists and why it does not serve:

- **Exact-title lookup** (`title_lookup`) finds a row by its whole title, in collections that declare it. A turn is a sentence, not a title.
- **The Records query** has `icontains`. A scan of every collection for every turn is unbounded work, and one collection's scan can already pass the query's time limit.
- **The claims projection** (`due_state`) holds item values for save routing. A store-bound read rebuilds it from every collection.
- **The page word index** (`lexstore`) covers pages. Its tables are derived by the page drain and have a second implementation in the Rust engine, so a row table there would couple rows to that drain.

`duplicate_facts.changed_rows` already follows the store's change log: `txns` and `audit_effects` name every row that each committed transaction changed, whichever writer made it. The index uses the same feed.

## Decisions

1. **A separate derived file.** `.record-words.sqlite` in the vault's state directory holds one FTS5 table and its cursor. Its row id is the store's `row_id`. It has two columns, `names` and `words`, plus the collection id. It stores stems, not text, and no reader serves its content: a hit is a row id that the governed reader must still release.

2. **What is indexed.** Stems come from `bm25.tokenize`, the page index's own rule, so scripts without spaces and accented words behave as they do for pages. `names` holds the values that name the row: the fields of `related_pages.subject_fields`, which are the natural key and the declared presentation title. `words` holds the other string fields without an enum, and the display text of links. Numbers, dates, booleans and enum values are not indexed. A value is cut at 500 characters. Only store-held collections with the `records` profile are indexed. A collection with no string field adds no rows.

3. **Which words of the turn count.** The turn and the caller's `focus` are tokenized with the query side of the same rule, and the shared function words (`working_set_index.STOPWORDS`) are dropped. A word is *distinctive* when all of these hold:
   - at most `records_word_collections` (2) collections have a row with it;
   - at most `records_word_rows` (25) rows hold it;
   - at most 1 in 100 pages of the page index holds it, when that index is ready.

   The bounds are counts from the vault itself. They replace a list of common words, which would not cover the person's languages.

4. **When words reach a collection.** A collection is reached by words when some row
   - has a distinctive word in `names`, or
   - holds at least two different words of the turn, one of them distinctive.

   One distinctive word that stands only in a long note of a row does not reach the collection. A name is what people ask by, and free text holds too many chance words.

5. **How it ranks and what it gets.** The route `row_words` is strong, after the four existing strong routes. At most two collections enter by this route alone. Such an entry serves only matching rows, never the newest ones, and its summary says so: "3 rows hold words of this message (zorblex, cable). They are not checked for relevance." It shares `records_max_collections`, `records_rows`, `records_max_chars` and the read deadline with the other entries.

6. **Matching rows first in a collection reached another way.** Within one collection a word counts when at most half of the collection's rows hold it. Rows rank by the number of different turn words, then by words in `names`, then by the newest change. They fill the entry first and the newest rows fill what is left. A collection that today reports `TOO_LARGE` or `NO_ORDER` serves its matching rows.

7. **The governed read stays the authority.** The index gives row ids only. `records_rows` reads those rows through the same admission, field plan and release as today, by row id, in one statement. A row that was retracted or changed since the index saw it is compared again: it is served only if its released values still hold the words.

8. **Only the unrestricted owner.** Counts over all rows would let a restricted caller infer hidden rows from what is distinctive. So the lookup runs only for the caller that `records_rows.edits_whole` accepts. Every other caller gets today's block, with one fixed sentence that does not depend on the turn.

9. **Following the store.** A worker reads the change log from its cursor `(store instance, last transaction)` in batches and rewrites the touched rows. A restored or replaced store fails the cursor check, and the index is rebuilt. A manifest change that alters which fields are strings or names rebuilds that collection's rows. The worker yields to foreground work as the other drains do. The lookup compares the cursor with the store's last transaction. If the index is behind, building, missing or unreadable, the lookup uses what it has, and `limits` says that words inside Records were not fully checked.

10. **Erasing.** When a source or row is erased from the store, the erase deletes the index file, and the worker builds it again. The index is small, so a rebuild costs less than proving that each stem is gone.

11. **A next step the agent can run.** When more rows match than the entry shows, or the lookup was incomplete for a collection that was reached, the entry's call is a Records query with an `icontains` filter on the field that matched.

## Two engines

A Rust engine will serve recall. The index file and the rule are engine-neutral: the reader needs the FTS5 table, the two counts, the page count of a word and the row reader by id. The tokenizer already has a Rust port for pages. The worker stays in one place, because it follows the store and not a writer. The cases are data: collections, rows, a turn and the expected rows. Both engines run the same files.

## Scale

- Lookup: one FTS5 query for each word of the turn, at most 32 words, and one read of at most `records_rows` rows for each entry. It does not grow with the number of rows, except through the length of a word's posting list. Each posting list is read to `records_word_rows + 1` for distinctiveness, and for decision 6 through the collection's own column filter with the same kind of bound.
- Building: one pass over the store's rows with string fields. A collection of numeric samples contributes nothing.
- The proof measures the added recall time, the build time and the file size at 100,000 rows, on the same instrument before and after.

## Risks

- **A chance name.** A word such as a first name can name a row that the turn does not mean. The entry says that relevance was not checked, and the bounds in decision 3 limit it to rare words. The proof counts such entries on ordinary turns that name nothing in Records.
- **A common brand.** A word that more than 25 rows hold is not distinctive. It then needs a second word, or a collection reached another way.
- **A misspelt name** is not found. That is the same limit as page search.

## Alternatives

- *Scan the collections that the turn already reached.* It helps the list that is too large, but not the collection that no word of the turn reaches, which is the commoner miss.
- *Tell the agent to query Records.* Recall says so today, and agents still answer without it.
- *Make each row an anchor.* Anchors are resolved in memory for each turn. Thousands of rows would slow every recall.
- *A column in the store.* It needs a schema migration, every write path and a downgrade story, for data that can be derived.
