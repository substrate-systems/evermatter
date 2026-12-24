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

   A collection with more than 20,000 rows is not indexed. The bound is a constant of the index module (`COLLECTION_ROWS`), not a setting. A collection without an indexable field is not indexed either. For both, the file records the state with the reason, so recall can tell "never covered" from "behind". A collection without an indexable field has nothing to find and never counts as unchecked.

3. **When a collection counts as read.** Its state is the store instance, the collection's generation, `audit_head` with that transaction's id, the manifest version, the tokenizer version and the index's own rule version. Every change of rows moves the generation and the head, whichever writer or engine made it. Transactions that keep the generation change no row and are skipped. When the state differs:
   - if only the generation and the head moved, the head that was read still stands at its transaction id, and each later transaction that moved the generation names its rows in `audit_effects`, only those rows are read again;
   - else the collection is read again in full. An import that names no rows and a restored store take this path.

4. **One writer, in one place.** A pass in the Python service that holds the writer lease is the only writer of the file. It starts at service start, after a commit that changed Records rows, and after a recall whose reply says that the index is behind, whichever engine made that reply. Starts within two seconds make one pass, and a start during a pass causes one more. A pass visits each collection once, commits each, yields to foreground work and ends. A cut pass goes on at the next start. Recall, in either engine and in any process, only reads the file. For a collection whose state differs, recall still uses the hits, because decision 11 checks each row again, and reports the collection as behind.

### Matching

The rules are code: `src/evermatter/record_words.py`, pure functions without a store, an index or a reply. This section gives the intent and the numbers. Where a wording could be read in two ways, the module and the shared cases decide, for both engines. The index may only narrow the rows that the rules see, never decide a match. It offers whole rows: for each stem, for each pair of stems in one value, and for each stem inside a collection that the turn names, one row more than the bound. A property test shows that this narrowing never changes a result.

5. **Which words of the turn count** (`words_of`). The surface words of the caller's `focus` and then of the turn, without the vault's effective stop words and bare numbers.
   - Hyphens split a word first, then apostrophes. A possessive ending is dropped.
   - Of a word that an apostrophe splits, the longest part counts when it has at least four letters: "l'imprimante" gives "imprimante". A word that ends in "n't" gives nothing, because "haven't" is no "haven".
   - A stretch in a script without spaces is split from a number or a brand in another script beside it.
   - The shortest word has three characters in a script with capital letters, and two in any other.
   - Two words with the same stems are one word. The first 64 words and 256 stems count. When a message holds more, the lookup counts as cut (decision 14).

6. **Scripts without spaces.** A turn is one long run there, and a name is a short one. A run is one word whose stems are its bigrams, without those that only carry grammar. It stands in a run of a value when more than half of the bigrams of the shorter one stand in the longer one, and a value may hold it in several runs. Every bound of the next decisions counts single stems, so a common name in a sentence does not hide a rare one. The reply names the part that matched, not the sentence.

7. **Distinctive.** A stem is distinctive when at most 25 rows and at most 2 collections hold it, and it is uncommon on pages. Both bounds are constants of the rules module (`WORD_ROWS`, `WORD_COLLECTIONS`), not settings. Uncommon means on at most 1 in 100 pages, and never fewer than 20 (`page_cap`). The bound is looser than the one that recall uses to rank pages, because a person writes about what they own. The counts come from the source of that ranking, `lexstore.carry_term_statistics` over the pages that this request admits, without superseded pages. When the counts cannot be read, only the word rule of decision 9 applies, and the lookup counts as cut.

8. **When words reach a collection.** One of its values
   - is a name or a label and holds a word by a distinctive stem, or
   - holds two different words of the turn by two stems that are both uncommon on pages and that at most 25 rows in all hold together in one value. A stem that both words have makes no pair.

   The second rule finds "zorblex cable" among many Zorblex rows and many cables. The index needs no pair lookup for a stem that many pages hold, or for one within the row bound, because it has offered those rows already.

9. **Which rows match.** Two cases:
   - *The turn reached the collection by another strong route.* Every row that satisfies decision 8 matches, so naming a collection never finds less than not naming it. Besides, a word counts there when at most 25 of that collection's rows hold its stem, in a value of any class and whatever its page count. Matching rows come first and the newest rows fill the remaining places. A collection that today reports `TOO_LARGE` or `NO_ORDER` serves its matching rows only.
   - *No other strong route reached it.* The collection is *reached by words*, also when a weak route reached it. The rows that match are those with a value that satisfies decision 8, and only they are served. A row that holds one distinctive word matches also beside a row that holds two: for "zorblex cable", every Zorblex and every cable is worth showing while they are few.

10. **Order.** Rows that satisfy decision 8 come before rows that only the word rule of a named collection adds, so naming a collection never moves the right row down. Then rows rank by the number of different turn words that the row holds in all its indexed values, where a name that is said twice counts once, then by the last transaction that changed them, newest first, then by row id, highest first. At most two collections are served as reached by words: the ones whose best row ranks first, then by collection id. Further ones are counted in the block's `omitted`, and decision 14 names their words. They come after collections with a strong route, and share `records_max_collections`, `records_rows`, `records_max_chars` and the block's deadline.

### The reply

11. **The governed read stays the authority.** The index gives row ids. `records_rows` reads those rows through the same admission, field plan and release as today. The current released values must still hold the words that made the row match, or the row is dropped. With no row left there is no entry. Each matching field is among the fields that a row shows, and `left_out` counts the fields that a row does not show. When the words found rows that the entry may not show, it stands without rows, because leaving it out would say that nothing matched.

12. **What the agent is told.** An entry reached by words says: "3 rows hold words of this message (zorblex, cable). They were not checked for relevance." After the sentences on the matching rows it says that any other rows of the list were not read or counted, because an agent could take the shown rows for the whole list. It stands after them, so that "they" and "them" mean the matching rows. Where `subject_records` serves the sums of the list, all its rows were counted, so the entry points at the sums and leaves the sentence out. The hook prints no count of rows not shown for such an entry, because nobody counted the list. `user_summary` counts the entry as found.
   - The call of an entry reached by words returns every matching row. The query engine searches text only in fields that a declared index holds, so the call asks for the rows by name: `in` on each part of the natural key that all these rows hold. A key of several parts can return more rows, never fewer. When these could fill more than one page, the entry says that others may stand beside them and that the call is read page by page. An entry whose call has no filter says the same of the whole collection.
   - The names in a call hold at most 600 characters, so that the reply can repeat it. The best ranked rows are kept, and the entry says that the call leaves rows out. A key that cannot be shown gives the collection's plain call, and the entry says that too.
   - Its order is the date order where a declared index leads with that date, else the query's default order.
   - At most 50 matching rows of a collection are read and checked. The entry counts further ones as the index gave them.
   - An entry without room for its rows still counts them and says how to read them. So `limits` does not call them unchecked. When no entry has room and recall found nothing else, `user_summary` says that recall reached Records, not that nothing matched.
   - An entry with another strong route keeps the call that it has today. That call has no filter, so it returns the matching rows among all others.

13. **The next step.** *Reached by words* means that no strong route but words reached the collection. Such an entry never gives `records_query`. The turn gets the move that it would get without the entry, with one exception: a recall that ran out of time says that it did not finish, and not that it found nothing.

14. **Coverage.** Three cases, told apart:
    - *The lookup was not done in full, and a covered row may be missing.* The index is behind, being built, missing or unreadable, the block's deadline cut the lookup, the page counts could not be read, or the message held more words than the lookup takes. `limits` says so.
    - *The collection is never covered.* It is kept in files, derived or above the row bound. `limits` says so only when the recall found nothing, because then the answer may stand there.

    - *The lookup was done, and rows hold a word that the reply shows no row for.* Decision 7 drops a word that too many rows or collections hold, decision 10 leaves further collections out, and an entry can lose its rows or its place to the time or the room. Without a sign the reply would deny what rows hold. So after the block is built, each word of the turn that rows hold is checked against the entries. `limits` names the words that no entry names: "Records hold "x" in Books, and "y" in Tools, and perhaps in further lists, in rows that this reply does not show", with the Records query. When recall found nothing else, `user_summary` says the same in place of "nothing matches".
      - Only words that are uncommon on pages are named, else ordinary words would be named on most turns.
      - At most two words are named, in the order of the lookup and none longer than 40 characters. When there are more, the sentence says so. It is one sentence of `limits`, which holds four, and it keeps its place among them. When this list has no room for a sentence about something that was not looked up, the last sentence kept says so in a few words. That addition is made only when the lookup ran.
      - Each word stands with lists that hold it, at most two, those with the most known rows first. They are examples, good places to look. A claim that they are all would need a count of every further list on every route, such as lists past the bounds, lists without a title and lists that the reply dropped, and the reader does not need it. So whenever the sentence names a list, it says "and perhaps in further lists", and it asks for the query on "every list that may hold it". A word without a known list stands apart: "and also "z" (lists not named)", so that it does not seem to stand in the list of another word.
      - A list is named by its title. The title comes from the admission that also decides whether the rows of the list are read, so a list that the caller may not see is never named. The block's `omitted` can count it. The titles are read after the rows of the store-held lists, because those rows need the time more, and before the rows of lists that are kept in files. Without time, or for a title of more than 60 characters, the word stands without that list.
      - A list of which the reply shows as many rows as are known to hold the word is not named for it, because these may be the same rows.
      - The call is described, not spelled: the index does not keep which field holds the word. The described call is the flat query, `query_records` on the list with an `icontains` filter on a text field. That filter needs no declared index, other than the typed query of decision 12. "Or its start" is said because the index compares stems and the filter compares characters.
      - The names of lists are the first to go. A reply that does not fit its room loses them before a limit, a row or a lead, so they never cost it anything else. Most replies of a full vault are cut, so when the finished reply has room left for the sentence with names, that sentence takes the place of the bare one.
      - When this sentence is the only limit, everything was searched. Then `user_summary` ends with the words in place of "Memory could not search everything".
      - A word is written as in the turn. Of a run in a script without spaces only one stem is named, because the rows are counted by stem and perhaps none holds the whole run.
      - A word that the rows no longer hold when they are read is not named. The lookup then counts as not done in full.
      - The words stand in `generation.record_words_unshown`, with `record_words_unshown_more` when there are more and their lists in `record_words_unshown_in`, beside the state of the other two cases, because they can hold at the same time.
      - A reply that is cut to its size can drop whole entries afterwards. It then says that Records rows were left out, and names the Records query.

    A collection that left the store and still stands in the index counts as one that the index is behind on. Its rows are dropped before the rules see them, and the other collections are served.

    For the owner, the existing sentence that recall serves only the newest rows is corrected.

15. **Only the unrestricted owner.** What is distinctive depends on counts over all rows. So the lookup runs only for a caller that `records_rows.edits_whole` accepts. Everyone else gets today's reply unchanged.

16. **Where it runs.** With the block's own reads, after the packet's reach is known. A collection that only words reached never gives the next step, so it needs no room reserved. The lookup in the index ends at two fifths of the block's time and the choice among its rows at half, so that the chosen rows can still be read. A choice that comes too late gives nothing, because a count of part of the rows can be too low; the lookup is then incomplete. A collection whose sums `subject_records` already serves shows its matching rows, and no others. How far it came stands in `generation.record_words`. The `records` block was never bound to one packet mode, so the lookup runs in both. A packet that abstains gets no block and so no lookup. In `anchors` mode that is every turn that resolves to nothing, so there a name that stands only in a row is not found.

17. **Pages are counted last.** Counting the pages that hold a stem costs more than the rest of the lookup, so only the stems that some indexed row holds are counted. A message that no row shares a word with costs no count.

### The setting

18. **Off until it is switched on.** `EVERMATTER_RECALL_RECORD_WORDS` switches the whole lookup. Its default is `off`, only `on` switches it on, and `record_word_recall.enabled` is the one place that reads it. A change takes effect when the service restarts.
    - With the setting off, the service starts no pass and follows no commit, so it writes no index file. Recall reads no index and counts no pages for it, and every reply is the one that recall gave before this change.
    - The file's name stays reserved while the setting is off, because an index that was built earlier can still stand in the state directory. Such a file is not read and not deleted. The next pass after the setting is switched on compares its states with the store, as after any stop.
    - The shipped skill does not describe the entries while the setting is off, because an agent would then look for something that no reply holds. Each entry says in its own summary what it is, so a trial with the setting on works without that text.
    - Switching on is a later step with its own delivery. It changes the default, adds the skill text and the user note, and needs the Rust side where the Rust engine serves recall.

## Two engines

The Rust engine will serve recall too. While the setting is on, an engine without the lookup must hand such a recall to Python, so that the two never answer differently. Today no other engine serves recall, and nothing hands one over: it is a requirement, and task 5.2 builds it. The setting is not switched on by default before both sides have the lookup. The file, the bounds and every tie-break above are engine-neutral. The Rust side only reads. The cases are data (collections, rows, a turn and the expected rows), and both engines run the same files.

## Scale

Each word reads its posting list to at most 26 rows, and a pair reads the intersection to the same bound. The query stops there, so the lookup does not grow with the number of rows, apart from intersecting two common words. The proof measures the added recall time, the pass and the file size at 20,000 rows for each of 10 collections, before and after on one instrument. At that size, a turn that fills both word bounds with words that rows hold does not finish its lookup in the time it has, and `limits` says so.

## Known limits

- A chance match is possible: a rare first name in a row that the turn does not mean, a word of a collection's title that also stands in another collection, or what an elision leaves ("o'clock" and "Wall clock"). The entry says so, and the proof counts such entries on ordinary turns.
- Not found: a name inside a joined word ("ZorblexPro") or joined to a brand in one run, a brand or a person's name of two letters, a name whose parts beside an apostrophe are all shorter than four letters, a name of one character, short parts beside a hyphen ("wi-fi"), a Japanese name in hiragana beside kanji, a name that is only a number, a name that the person types with an accent that the row lacks, a name that is shorter than the ending an apostrophe joins to it, two names that are both common and stand in one unspaced sentence, a misspelt name, a name inflected in a language that the stemmer does not cover, and a name that stands only in a remark of more than four words or in long text.
- When recall finds an unrelated page, a collection that is never covered stays unmentioned.
- The reply can still say that nothing matches, although rows hold a word of the turn, among others when:
  - the word stands in a field that the index does not read: a link, a list, an object, an enum, a number, a date, or a text field that refers to another row. The index reads only text fields without such a reference;
  - the word is a name of digits only, has two letters, or breaks into such parts, as "wi-fi" does;
  - many pages hold the word, or it stands only in a remark of more than four words. These are left silent on purpose, because naming them would name ordinary words on most turns;
  - it stands in long text, or it is one of the other names under "Not found".
- For a moment after a save, the new row is not found by words. The reply says that the collection is behind.
- Retracting a row keeps its history in the store. The index drops its words, but it is not a way to erase data.

## Alternatives

- *Follow the store-wide change log with one cursor.* It misses rows that an import adds without naming them, and a restore can move the store behind the cursor.
- *A standing worker.* Commits are the only thing that makes the index stale, so a pass after a commit is enough.
- *Recall reads small changes into the index itself.* Then every engine and process that serves recall would write the file.
- *Scan only collections that the turn already reached.* It helps the list that is too large, but not the collection that no word of the turn reaches, which is the commoner miss.
- *Tell the agent to query Records.* Recall says so today, and agents still answer without it.
- *Make each row an anchor.* Anchors are resolved in memory for each turn, so thousands of rows would slow every recall.
