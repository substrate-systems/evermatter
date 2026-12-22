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

### The index

1. **A separate derived file.** `.record-words.sqlite` in the vault's state directory. One FTS5 table holds one entry for each indexed value: its stems, the row id, the field's position, the collection and the value's class (decision 2). One table holds, for each collection, the state that was read. `reserved_paths` and the sidecar registry list the file.

2. **What is indexed, and in which class.** String values without an enum, in current rows of collections that are held in the store with the `records` profile.

   | Class | Values | What it can do |
   |---|---|---|
   | name | the natural key, the presentation title and the `title_lookup` field, up to 40 words | one word or a pair |
   | label | any other value of at most 4 words | one word or a pair |
   | phrase | any other value of 5 to 8 words | a pair only |

   Longer values, row bodies, links, lists, numbers, dates and enum values are left out. In a script without spaces, 3 characters count as one word. A brand in a model field is a label. A short remark is a phrase, so one common word in it reaches nothing.

   A collection with more than `records_word_scan_rows` (20,000) rows is not indexed. A collection without an indexable field is not indexed either, and never counts as unchecked.

3. **When a collection counts as read.** Its state is the store instance, the collection's generation, `audit_head` with that transaction's id, the manifest version, the tokenizer version and the index's own rule version. Every change of rows moves the generation and the head, whichever writer or engine made it. Transactions that keep the generation change no row and are skipped. When the state differs:
   - if only the generation and the head moved, the head that was read still stands at its transaction id, and each later transaction that moved the generation names its rows in `audit_effects`, only those rows are read again;
   - else the collection is read again in full. An import that names no rows and a restored store take this path.

4. **One writer, in one place.** A pass in the Python service that holds the writer lease is the only writer of the file. It starts at service start, after a commit that changed Records rows, and after a recall whose reply says that the index is behind, whichever engine made that reply. Starts within two seconds make one pass. The pass visits each collection once, commits each, yields to foreground work and ends. A cut pass goes on at the next start. Recall, in either engine and in any process, only reads the file. For a collection whose state differs, recall still uses the hits, because decision 11 checks each row again, and reports the collection as behind.

### Matching

5. **Which words of the turn count.** The surface words come from `working_set_index.tokens_of` over the turn and the caller's `focus`. A possessive ending is dropped. A word with a hyphen counts as its parts. Any other word that an apostrophe splits is dropped, so "don't" never looks for "don". A word is left out when the vault's effective stop words hold its surface form, when it is a bare number, or when it is written in an alphabet and has fewer than three characters. Two words with the same stem are one word. The first 32 count.

6. **Scripts without spaces.** A turn is one long run there, and a name is a short one. So a run of the turn matches a value's run when more than half of the content bigrams of the shorter run stand in the longer one. Candidates come from the run's bigrams that at most 200 values hold. A run counts as one word, and its rows are the rows that match.

7. **Distinctive.** A word is distinctive when at most 25 rows (`records_word_rows`) and at most 2 collections (`records_word_collections`) hold it, and it is within the page bound: at most 1 in 100 pages, with a floor of 20 pages. Pages are counted as recall's own weak-evidence check counts them, without navigation pages. For a run, the page count is the one of its rarest matching bigram. When page counts cannot be read, only decision 9 applies and the lookup counts as incomplete.

8. **When words reach a collection.** One of its values
   - is a name or a label and holds a distinctive word, or
   - holds two different words of the turn that are both within the page bound, and at most 25 rows in all hold both in one value.

   The second rule finds "zorblex cable" among many Zorblex rows and many cables. A pair with an already distinctive word is not looked up again.

9. **In a collection reached another way.** A word counts there when at most 25 of that collection's rows hold it, in any class. For a strong route, matching rows come first and the newest rows fill the remaining places. A collection that today reports `TOO_LARGE` or `NO_ORDER` serves its matching rows. A weakly reached collection that decision 8 also reaches is served as *reached by words*: matching rows only.

10. **Order.** Rows rank by the number of different turn words that the row holds in all its values, then by the last transaction that changed them, newest first, then by row id, highest first. At most two collections are served as reached by words: the ones whose best row ranks first, then by manifest path. They come after collections with a strong route, and share `records_max_collections`, `records_rows`, `records_max_chars` and the block's deadline.

### The reply

11. **The governed read stays the authority.** The index gives row ids. `records_rows` reads those rows through the same admission, field plan and release as today. The current released values must still hold the words that made the row match, or the row is dropped. With no row left there is no entry. Each matching field is among the fields that a row shows.

12. **What the agent is told.** An entry reached by words says: "2 rows hold words of this message (zorblex, cable). They were not checked for relevance." `user_summary` counts it as found. Its call returns every matching row: it takes any of the matched fields with `icontains` on the word as the rows spell it, and both words where a pair matched. Its order is the collection's date order, or the query's default where the collection has none.

13. **The next step.** *Reached by words* means that no strong route but words reached the collection. Such an entry never gives `records_query`. The turn gets the move that it would get without the entry, with one exception: a recall that ran out of time says that it did not finish, and not that it found nothing.

14. **Coverage.** Two cases, told apart:
    - A collection whose index is behind, being built or missing may hold a row that recall would have found. `limits` says so.
    - Collections in files, derived collections and collections above the row bound are never checked. `limits` says so only when the recall found nothing, because then the answer may stand there.

    The existing sentence that recall serves only the newest rows is corrected.

15. **Only the unrestricted owner.** What is distinctive depends on counts over all rows. So the lookup runs only for a caller that `records_rows.edits_whole` accepts. Everyone else gets today's reply unchanged.

16. **Where it runs.** After the packet's own reach is known and before the next step's room is reserved, because a new strong reach changes that room. The `anchors` packet mode, which exists for rollback, is unchanged.

## Two engines

The Rust engine will serve recall too. Both sides of this change merge together, so that the two never answer differently. The file, the bounds and every tie-break above are engine-neutral. The Rust side only reads. The cases are data (collections, rows, a turn and the expected rows), and both engines run the same files.

## Scale

Each word reads its posting list to at most 26 rows, and a pair reads the intersection to the same bound. The query stops there, so the lookup does not grow with the number of rows, apart from intersecting two common words. When the block's deadline cuts the lookup, it counts as incomplete. The proof measures the added recall time, the pass and the file size at 20,000 rows for each of 10 collections, before and after on one instrument.

## Known limits

- A chance name is possible: a rare first name in a row that the turn does not mean. The entry says so, and the proof counts such entries on ordinary turns.
- Not found: a name inside a joined word ("ZorblexPro"), a brand of two letters, a misspelt name, a name inflected in a language that the stemmer does not cover, and a name that stands only in long text.
- For a moment after a save, the new row is not found by words. The reply says that the collection is behind.
- Retracting a row keeps its history in the store. The index drops its words, but it is not a way to erase data.

## Alternatives

- *Follow the store-wide change log with one cursor.* It misses rows that an import adds without naming them, and a restore can move the store behind the cursor.
- *A standing worker.* Commits are the only thing that makes the index stale, so a pass after a commit is enough.
- *Recall reads small changes into the index itself.* Then every engine and process that serves recall would write the file.
- *Scan only collections that the turn already reached.* It helps the list that is too large, but not the collection that no word of the turn reaches, which is the commoner miss.
- *Tell the agent to query Records.* Recall says so today, and agents still answer without it.
- *Make each row an anchor.* Anchors are resolved in memory for each turn, so thousands of rows would slow every recall.
