# Design

## 1. What a name is

Every plain text field that is no reference can name a row, because collections put the name of a thing in different fields, often an optional one, and key the row by a code. Its value is a name when it is the declared title or the whole natural key, or when at most five rows of the collection hold its key in that field. So a city or a status that many rows share names none of them. A part of a natural key of several fields is held to the same bound. When more rows share it, as with a title that is logged once for each evening, recall serves none of them and gives the collection, the count and the call that lists them. The schema and the rows decide this, and code holds no field name.

The key of a name is its words in order: NFKC, case folded, accents removed, split at everything that is neither a letter, a digit nor a mark, with apostrophes removed. "The Lantern's Hour" gives `the lanterns hour`. A second key leaves out leading stopwords of the vault's conventions while at least two other words stay. Text without spaces between words is matched by the character pairs of the existing tokenizer, which must stand together and in order. A value made only of signs, and a field that holds a link, give no key.

The index holds the key of every such value of at most 300 characters. The stopwords and the Unicode version belong to the rules that a state of the index records, so a change of either makes the index read again. The title lookup reads all of them. Recall reads those of one to eight words that are not digits alone.

## 2. When a turn holds a name

Recall forms each stretch of one to eight words of the turn and of the caller's focus and looks up its key. Marks between words do not end a stretch, so "Dr. Quill's Clinic" is one name. The last word is also tried without what follows its last apostrophe. A turn has at most 512 words for this. A longer one says that it was not checked in full.

The lookup does not ask for each stretch. From each start it goes on to the next word only while some key of the index begins with the words so far. One seek answers that, so a long message costs few seeks. Where the key of a stretch can differ from the keys of its words joined, the stretch is keyed as a whole. The lookup of each stretch on its own stays in a test, and both must find the same names.

A real word is one that is no stopword. In text without spaces, each three characters count as one word, as in the word lookup. A name is strong when it has three real words or more, or two of which one is uncommon on pages by the count of the word lookup. When the pages cannot be counted in time, a name of two words is not strong. A strong name finds its row in any spelling that gives the key. Every other name is weak. It finds its row only when the turn writes it exactly as the row does, with a capital letter, and not at the start of a sentence, where every word has a capital. A turn or a focus that holds nothing but the name passes at its start too, because nothing else can be meant. In a script without capitals neither the capital nor the place is tested. When a weak name fails only these tests, the reply brings no row, because this is the case of ordinary words. When recall found nothing else, its first sentence can still say that a title may match in Records, and name the tool that checks it. A weak name of one word needs one thing more for that: the turn writes it with a capital inside a sentence, or holds nothing else. So an everyday word in small letters changes nothing in the reply. The next step stays as it is, because a name that only looks like a stored one is too weak to replace it.

When one found stretch lies inside another, only the longer counts. A strong name counts without its leading stopwords too. So "the North Quay Inn" finds a row "The North Quay Inn" first, and then a row "North Quay Inn".

Names that differ only in their signs share a key, as "V", "V++" and "V#" do, because the key leaves signs out. The key alone cannot say which of them the turn means. So the stored spellings of the key are compared with the text around the stretch. Those that stand in the turn with their signs are written there, and at one place the longest of them counts. A weak name means only the written spelling. A strong name means every spelling, and the written one goes first. Each other one follows it with its own count, because the turn can leave a sign out, and the sign that ends a sentence can look like a part of the name. So a found row never hides another row of the same name. Without a written spelling, a strong name counts all of them as one. The comparison of a strong name leaves out case, accents and apostrophes, and also a leading stopword that the turn leaves out, because they make no other name. A weak name still needs its exact spelling. The text decides this, and code holds no list of signs. A shared table of cases tests that both engines read the same spelling.

The rule was counted without a model on real rows before this text was written, in both directions: how many ordinary messages get a row, and how many stored names are found in plain questions. Six forms were compared. This one gave no ordinary message a row and found most names. A form without the condition on two-word names found more and crossed into ordinary messages. Tasks 3.1 and 3.2 repeat both counts with the finished code, with pass marks.

## 3. The index

The file `.row-names.sqlite` has its own version and its own state for each collection, as the word index has. It shares that module's way to read the changes of a collection, and nothing else. Two features with two switches in one file would need two states for each collection, and a switch that was off for a while would leave stale entries that count as current.

`names(key, collection, row_id, field, flags)` has an index on the key and one on the collection and row, so that a changed row costs one seek. A count for each value of a collection keeps the bound of five without a scan. Only the holder of the writer lease builds the file. Any process that meets damage may write one thing, the mark described below.

A pass holds no snapshot of the store while it reads the rows, because it can be long. Before it commits a collection, it reads the collection's state in the store again. When the state has moved on, the pass reads the rows that changed since, in the same commit, until both states are equal. So the index never vouches for a state whose names it does not hold.

A pass reads one collection at most three times. The second read takes in what was saved during the first, and the third what was saved during the short second one. A collection that still changes is in an import. Then the pass undoes what it read of that collection, so the collection stays behind and is not wrong, and goes on with the next one. It asks for another pass, which starts after a rest as long as the pass that asked. No commit makes the rest shorter. So such passes take at most half of the time of a long import. The cost is that changes in other collections wait for the same rest. The word index does all of this too.

The pass runs after a commit and at the start. A collection stands in one of three states:

- current: the lookups vouch for it;
- behind: a commit is not read yet. Recall says that names were not checked in full. The title lookup reads the declared index of the collection when it has one, as today. It counts the collection as not checked in full in both cases, because a declared index knows only the exact spelling. It advises to try again;
- never covered: it has more than 200,000 rows, is kept in files, is derived from other data, or the pass could not read it. It leaves this state when the collection changes. Recall speaks of it only when it found nothing, as the word lookup does. The title lookup reads its declared index when it has one, and counts it as not checked in full.

A damaged page can show only when a lookup reads it. That lookup then marks the file, in place of its version, and asks for a pass, which builds a new file. Until then no lookup reads the marked file, and every collection counts as behind. The Rust engine sees the mark too. When the file takes no mark, because it is locked or cannot be written, only the process that met the damage leaves the file. A slow lookup that opened the old file can mark the new one. That costs one more pass. A file that lacks a table, an index or a trigger needs no mark: every lookup in Python and every pass sees the gap, and treats the file as one of another version. The Rust engine of this change checks only the version. A missing table makes its query fail, so it hands the recall to Python. A missing index or trigger it does not see until the next pass. The title search in Rust, a later change, adds the full check to that engine. A title lookup that meets the damage answers from the declared indexes in the same request.

The file is registered with the other derived files, so that backup, reset and the guard on reserved paths know it.

## 4. What recall serves

The finds take the path of the word lookup: a read by row id under the caller's admission, a check that the current value still gives the key, and the reply form with `matched`.

A row found by a strong name comes first, then one found by a weak name, then one that has another spelling of a strong name. All come before rows that are only new, also inside one collection, and after the rows of another collection that the turn named. The block gives rows of a few collections only. Those found by name take their places right after those that the turn named, before any that was reached in another way. At most five rows for each name and three collections are served. The spellings of one name share the five rows, and the written one takes them first. The entry gives the count of the others and the `query_records` call that lists them. When several fields hold the name, their rows are joined first, and only then bounded and counted, so a row counts once.

When the reply is too small for the rows, the collection's title and that call stay before any lead that only shares words with the turn. The next step of the reply is that call, unless one of the moves applies that the present requirements put before a read of Records.

The lookup runs before the optional blocks, with a reader and a time of its own. That time is up to one second. The work is a few seeks in the index, so only a slow service meets the end of it, and the blocks after it keep their own time. A name that the turn writes as its row does needs no count of the pages, so it is chosen first. The count comes after that and only adds names and spellings, so a count that fails or takes too long never takes away a name that was found. When the time ends, recall serves each name that was finished. The longest name goes first, so a cut never serves a name inside a longer one that it did not reach. When it was cut, or the index is behind for a collection, `limits` says that names in Records were not checked in full. A policy, a tombstone or an excluded folder can make a collection decide its rows one by one. The lookup serves no row of such a collection, so it counts as one that the index never covers. Recall asks this of every collection that the caller sees, not only of those with a hit. So the reply is the same for a withheld row, for a readable one and for a name that no row has. A collection that is withheld whole stays unmentioned, as everywhere. A recall that ran out of time says that in its first sentence, before any sentence about names and before the rows that it found.

## 5. Title lookup

For the unrestricted owner, `query_records` with a title reads the index for every covered collection, also a declared one. A collection for which the index is behind or that it never covers is read by its declared index when it has one. A title that the index cannot hold, because it is made only of signs or is too long, is looked up in the declared indexes of all collections, as today.

Matches are ordered: the title as typed first, then by collection and row id. In each field, the key of the title as typed goes before the key without its leading stopword, so a value that many rows share never hides the one row that has the whole title. A page's continuation binds the title, the scope, and for each collection its generation and which of the two indexes answered. A changed generation gives today's answer for a changed scope: start again. Each row is read again under admission before it is released, on every page. It shows its stored title, the field that held it, the scalar fields of its natural key, and the `details` of a declaration. A key field that holds a list or an object is left out, because the reader of the matches takes only scalar values. The row's reference still names it.

A value that more than five rows hold in a field that is neither key nor declared title is no name. The reply then gives the collection, the field and the count, and a filter with each stored spelling that lists the rows.

The reply says that no row is named so only when every visible collection was checked. Otherwise it says how many were not, and that the title can still be stored. A reply without a match says that long text, links and, where no title is declared, titles made only of signs were not searched. The advice to declare a title goes only to a collection that the index never covers.

Restricted callers keep today's lookup. A count over rows that they may not read must not show.

## 6. The engines

In recall, the Rust engine forms the same keys and reads the index. It hands the recall to Python when a key is equal and the name has two real words, or one that passes the test of a weak name. It does not count pages, so a few recalls go to Python and find nothing there. It also hands over when the index is absent, of another version or behind. A collection that is never covered is no reason to hand over: the engine says so itself, by the rule of design 3. A collection that decides its rows one by one needs no rule here, because the engine serves no recall of a vault with a policy, a tombstone or an excluded folder. When a weak name is the only find and fails its test, the engine gives the first sentence of design 2 itself. It also answers a turn of more than 512 words, and says as Python does that it was not checked in full. A shared table of cases tests that both sides form the same keys.

While the setting is on, the Rust engine hands every title lookup of the unrestricted owner to Python.

The hook of the coding agents waits less than a second for a recall. Task 3.3 therefore counts the hand-overs and times them through that door. When the 95th percentile of the hand-overs does not fit the hook's wait, a hand-over there would cost the whole recall. That door then keeps the engine's reply, and its next step names the title lookup, because the hook does not show `limits`.

## 7. Way back

`EVERMATTER_RECALL_ROW_NAMES=off` stops the lookups and the pass. Switched on again, the first pass compares each collection's state with the store and reads what changed. The file can be deleted at any time.
