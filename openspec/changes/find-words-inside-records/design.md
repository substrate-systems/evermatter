# Design

## Context

`records_digest` builds the `records` block. Reach comes from the packet: a resolved title or alias, a claims match, a method, a link. `records_rows.read_store` then reads the newest rows by a date. Without a usable date index it scans at most `records_scan_rows` rows, else the entry says that the collection is too large. No step reads row text for the turn.

What exists and why it does not serve:

- **Exact-title lookup** (`title_lookup`) finds a row by its whole title, in collections that declare it. A turn is a sentence, not a title.
- **The Records query** has `icontains`. A scan of every collection for every turn is unbounded work.
- **The claims projection** (`due_state`) holds item values for save routing. A store-bound read rebuilds it from every collection.
- **The page word index** (`lexstore`) covers pages, and the Rust engine has its own writer for it.
- **`dataset_values`** is the closest: a derived word index over the values of small preserved datasets, brought up to date at query time. It covers files in the vault, not store rows, and serves search. This design takes its two rules: no writer maintains the index, and no hit is trusted before the source is read again.

## Decisions

1. **A separate derived file.** `.record-words.sqlite` in the vault's state directory. One FTS5 table holds one entry for each short value: its stems, the row id, the field's position and the collection. One table holds, for each collection, the state that was read. `reserved_paths` and the sidecar registry list the file.

2. **What is indexed.** String values of at most 8 words, from any field without an enum, in current rows of collections that are held in the store with the `records` profile. A name is short wherever it stands: in the key, in a model field or in a person field. Longer text, row bodies, links, lists, numbers, dates and enum values are left out. A collection with more than `records_word_scan_rows` (20,000) rows is not indexed and counts as unchecked.

3. **How a collection counts as read.** The state is the collection's `audit_head`, generation and manifest version. `audit_head` is the hash of its last event, so an import, a revision or a restored store changes it, whichever writer or engine made the change. When the state differs from the one that was read:
   - if the head that was read is still an event of that collection, and every later transaction names its rows in `audit_effects`, only those rows are read again;
   - else the collection is read again in full.

   A `legacy_import` transaction names no rows, so it always takes the second path. So does a collection without a head.

4. **When it is brought up to date.** Recall reads changes of at most 200 rows itself, before the lookup. For more it starts one background pass and goes on. The pass takes one collection at a time, commits each, and yields to foreground work. It ends when nothing is left. The service that holds the writer lease runs it. A pass that is cut starts again at the first collection whose state differs. There is no standing worker.

5. **Which words of the turn count.** The surface words come from `working_set_index.tokens_of` over the turn and the caller's `focus`. A possessive ending is dropped, and a word with a hyphen counts as its parts. A word is left out when the vault's effective stop words hold its surface form, when it is a bare number, or when it has fewer than three characters in a script with spaces. A run in a script without spaces is one word and matches as `bm25.unit_present` decides. The first 32 different words count.

6. **Distinctive.** A word is distinctive when at most 25 rows (`records_word_rows`) and at most 2 collections (`records_word_collections`) hold it, and at most 1 in 100 pages does, with a floor of 20 pages. When the page counts cannot be read, only decision 8 applies and the lookup counts as incomplete.

7. **When words reach a collection.** Some value in it
   - holds a distinctive word, or
   - holds two different words of the turn, at most 25 rows in all hold both in one value, and at least one of the two is within the page bound.

   The second rule finds "zorblex cable" among many Zorblex rows and many cables.

8. **In a collection reached another way.** A word counts there when at most 25 of that collection's rows hold it. Matching rows come first and the newest rows fill the remaining places. A collection that today reports `TOO_LARGE` or `NO_ORDER` serves its matching rows. A weakly reached collection gets rows only if decision 7 reaches it too, and then the entry names the word route.

9. **Order.** Rows rank by the number of different turn words they hold, then by the last transaction that changed them, newest first, then by row id. At most two collections enter by words alone: the ones whose best row ranks first, then by manifest path. They come after collections with another strong route, and share `records_max_collections`, `records_rows`, `records_max_chars` and the block's deadline.

10. **The governed read stays the authority.** The index gives row ids. `records_rows` reads those rows through the same admission, field plan and release as today. The current released value must still hold the word, or the row is dropped. With no row left there is no entry. The matching field is always among the fields that a row shows.

11. **What the agent is told.** An entry reached by words says: "2 rows hold words of this message (zorblex, cable). They were not checked for relevance." `user_summary` counts it as found. Its call filters the matching field with `icontains` on the word as the row spells it. Such an entry gives no `next_action`, so a chance match never displaces another next step.

12. **Only the unrestricted owner.** What is distinctive depends on counts over all rows. So the lookup runs only for a caller that `records_rows.edits_whole` accepts. Everyone else gets today's reply unchanged.

13. **Where it runs.** After the packet's own reach is known and before the next step's room is reserved, because a new strong reach changes that room. The `anchors` packet mode, which exists for rollback, is unchanged.

## Two engines

The Rust engine will serve recall too. Both sides of this change merge together, so that the two never answer differently. The index file, the bounds and every tie-break above are engine-neutral. The Python pass is the only writer of the file. The cases are data (collections, rows, a turn and the expected rows), and both engines run the same files.

## Scale

Each word reads its posting list to at most 26 rows, and a pair reads the intersection to the same bound. The query stops there, so the lookup does not grow with the number of rows, apart from intersecting two common words. A recall reads at most `records_rows` rows for each entry. The proof measures the added recall time, the pass and the file size at 20,000 rows for each of 10 collections, before and after on one instrument.

## Known limits

- A chance name is possible: a rare first name in a row that the turn does not mean. The entry says so, and the proof counts such entries on ordinary turns.
- Not found: a name inside a joined word ("ZorblexPro"), a misspelt name, a name inflected in a language that the stemmer does not cover, and a name that stands only in long text.
- Retracting a row keeps its history in the store. The index drops its words, but it is not a way to erase data.

## Alternatives

- *Follow the store-wide change log with one cursor.* It misses rows that an import adds without naming them, and a restore can move the store behind the cursor.
- *A standing worker.* Nothing needs the index between recalls.
- *Scan only collections that the turn already reached.* It helps the list that is too large, but not the collection that no word of the turn reaches, which is the commoner miss.
- *Tell the agent to query Records.* Recall says so today, and agents still answer without it.
- *Make each row an anchor.* Anchors are resolved in memory for each turn, so thousands of rows would slow every recall.
