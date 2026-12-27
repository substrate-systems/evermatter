# Design

## 1. What a name is

A field names a row when it is part of the natural key, is the field of `title_lookup` or of a presentation title, or is a required text field that is no reference. The schema decides this, so code holds no field name. The last kind matters most: a collection often keys its rows by a code and holds the title in a required field.

A required field can also hold a status or a kind. Decision 2 keeps such values from finding rows by chance, and decision 4 bounds how many rows one name can bring.

The key of a name is its words in order: NFKC, case folded, split at everything that is neither a letter, a digit nor a mark, with apostrophes removed. "The Lantern's Hour" gives `the lanterns hour`. A name has at most eight words. A name of digits alone has no key. A second key leaves out leading stopwords of the vault's conventions, while at least two other words stay. Text without spaces between words is split into the units of the existing tokenizer.

## 2. When a turn holds a name

Recall forms each stretch of one to eight words inside a sentence of the turn and of the caller's focus, and looks up its key. The last word is also tried without what follows its last apostrophe, so "the Lantern's Hour's ending" finds the row. A turn has at most 512 words for this; a longer one says that it was not checked in full.

A stretch finds a row when all of these hold:

- the whole key is equal;
- at least one word is no stopword and is uncommon on pages, by the count that the word lookup uses;
- a key of one word is written in the turn as the row writes it, starts with a capital letter and does not start a sentence.

When one found stretch lies inside another, only the longer counts.

This rule was counted without a model before this text was written, on ordinary messages that ask for nothing in Records. It stayed within the limit that the word lookup missed. Task 3.1 repeats the count with the finished code.

## 3. The index

`names(key TEXT, entry INTEGER, PRIMARY KEY(key, entry)) WITHOUT ROWID` stands beside the word entries, with the same entry numbers. The pass writes both in one commit for each collection, from the same read, so one state describes both. The word entries are written only while the word switch is on. The bound of 20,000 rows holds for word entries. For names it is 200,000.

The version of the file rises, so the first pass after an upgrade builds the table. An older release that finds a newer version resets the file, as today.

## 4. What recall serves

The finds take the path of the word lookup: a read by row id under the caller's admission, the check of the current value, and the reply form with `matched`. The check compares the whole key with the current value of one naming field. A row that no longer passes is left out.

A row found by name comes before every other row and does not count toward the two collections that words may bring. At most three collections and five rows for each name are served. When more rows hold the name, the entry gives their number and the `query_records` call that lists them. When the reply is too small for the rows, the collection's name and that call stay before any incidental lead.

The lookup runs before the optional blocks and has its own share of the time. When it was cut, or the index is behind for a collection, `limits` says that names in Records were not checked in full.

## 5. Title lookup

For the unrestricted owner, `query_records` with a title reads the declared indexes as today and the name table for all other collections. A row is read again under admission before it is released. It shows its stored title and the fields of its natural key. A collection whose state in the index is current counts as checked. The summary says "no row has this title" only when each visible collection was checked. Otherwise it names how many were not, and that the title can still be stored.

Restricted callers keep today's lookup: a count of rows that they may not read must not show in a count of matches.

## 6. The engines

The Rust engine forms the same keys and looks them up. A hit hands the recall to Python with its own reason. An index that is absent or of another version hands over too. A shared table of cases tests that both sides form the same keys.

## 7. Way back

`EVERMATTER_RECALL_ROW_NAMES=off` stops the lookups and the writing of names. The file can be deleted at any time.
