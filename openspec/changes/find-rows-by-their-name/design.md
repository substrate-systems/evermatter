# Design

## 1. What a name is

Every plain text field that is no reference can name a row, because collections put the name of a thing in different fields, often an optional one, and key the row by a code. Its value is a name when it belongs to the natural key or the declared title, or when at most five rows of the collection hold it. So a city or a status that many rows share names none of them. The schema and the rows decide this, and code holds no field name.

The key of a name is its words in order: NFKC, case folded, accents removed, split at everything that is neither a letter, a digit nor a mark, with apostrophes removed. "The Lantern's Hour" gives `the lanterns hour`. A second key leaves out leading stopwords of the vault's conventions while at least two other words stay. Text without spaces between words is split into the units of the existing tokenizer.

The index holds the key of every such value of at most 300 characters. The title lookup reads all of them. Recall reads those of one to eight words that are not digits alone.

## 2. When a turn holds a name

Recall forms each stretch of one to eight words of the turn and of the caller's focus and looks up its key. Marks between words do not end a stretch, so "Dr. Quill's Clinic" is one name. The last word is also tried without what follows its last apostrophe. A turn has at most 512 words for this. A longer one says that it was not checked in full.

A real word is one that is no stopword. A name is strong when it has three real words or more, or two of which one is uncommon on pages by the count of the word lookup. A strong name finds its row in any spelling that gives the key. Every other name is weak. It finds its row only when the turn writes it exactly as the row does, with a capital letter, and not at the start of a sentence. When a weak name fails only that test, the reply brings no row and says nothing: this is the case of ordinary words.

When one found stretch lies inside another, only the longer counts.

The rule was counted without a model on real rows before this text was written, in both directions: how many ordinary messages get a row, and how many stored names are found in plain questions. Six forms were compared. This one gave no ordinary message a row and found most names. A form without the condition on two-word names found more and crossed into ordinary messages. Tasks 3.1 and 3.2 repeat both counts with the finished code, with pass marks.

## 3. The index

The file `.row-names.sqlite` has its own version and its own state for each collection, as the word index has. It shares that module's way to read the changes of a collection, and nothing else. Two features with two switches in one file would need two states for each collection, and a switch that was off for a while would leave stale entries that count as current.

`names(key, collection, row_id, field, flags)` has an index on the key and one on the collection and row, so that a changed row costs one seek. A count for each value of a collection keeps the bound of five without a scan. Only the holder of the writer lease writes. A collection of more than 200,000 rows is not covered, and the lookups say so.

The pass runs after a commit and at the start. While it is behind for a collection, both lookups count that collection as not checked.

## 4. What recall serves

The finds take the path of the word lookup: a read by row id under the caller's admission, a check that the current value still gives the key, and the reply form with `matched`.

A row found by a strong name comes before rows that are only new. It does not come before the rows of a collection that the turn named. At most five rows for each name and three collections are served. The entry gives the count of the others and the `query_records` call that lists them.

When the reply is too small for the rows, the collection's title and that call stay before any lead that only shares words with the turn. The next step of the reply is that call.

The lookup runs before the optional blocks and has its own share of the time. When it was cut or could not check a collection, `limits` says that names in Records were not checked in full.

## 5. Title lookup

For the unrestricted owner, `query_records` with a title reads the index for every covered collection, also a declared one. A collection that the index does not cover and that has a declared index is read by that one, as today.

Matches are ordered: the title as typed first, then by collection and row id. A page's continuation binds the title, the scope and the generation of each collection that it read. A changed generation gives today's answer for a changed scope: start again. Each row is read again under admission before it is released, on every page. It shows its stored title, the field that held it and the fields of its natural key.

A value that more than five rows hold in a field that is neither key nor declared title is no name. The reply then gives the collection, the field and the count, and the filter that lists the rows.

The reply says that no row is named so only when every visible collection was checked. Otherwise it says how many were not, and that the title can still be stored. It says that long text was not searched.

Restricted callers keep today's lookup. A count over rows that they may not read must not show.

## 6. The engines

In recall, the Rust engine forms the same keys and reads the index. It hands the recall to Python when a key is equal and the name has two real words, or one that passes the test of a weak name. It does not count pages, so a few recalls go to Python and find nothing there. It also hands over when the index is absent, of another version or behind. A shared table of cases tests that both sides form the same keys.

While the setting is on, the Rust engine hands every title lookup of the unrestricted owner to Python.

The hook of the coding agents waits less than a second for a recall. Task 3.3 therefore counts the hand-overs and times them through that door. When the median of the hand-overs does not fit the hook's wait, that door keeps the engine's reply and gets the limit that names were not checked.

## 7. Way back

`EVERMATTER_RECALL_ROW_NAMES=off` stops the lookups and the pass. Switched on again, the first pass compares each collection's state with the store and reads what changed. The file can be deleted at any time.
