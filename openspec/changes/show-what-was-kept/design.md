## Context

A search can show that something is there. It cannot show that it is absent: other words or another language hide a thing that was saved. It also seldom comes back empty, because the hybrid search returns the nearest pages without a floor. So a sentence for the empty search alone would hardly ever appear.

Three records hold saves by time:

- `log.md` and its archives hold logged page writes. Their bodies identify fact changes, moves and file-based row changes. A caller without permission to write the log and evidence under raw protection can leave no entry.
- The store's transactions identify row changes by time. File-based collections record changes in `log.md` on the owner's calendar day, using UTC when no zone is set.
- The write intake, with the saves that failed or wait. `review_memory(mode="queued-write")` lists them for the caller who may read them.

Nothing joins them by day, and no reply names a kept fact by its words.

## Goals / Non-Goals

**Goals:** a person can ask what was kept on a day, and never hears a guess as a fact.

**Non-Goals:** better ranking; the app that made a save; a claim that something was never saved.

## Decisions

### 1. The sentence after a save stays as it is

A version that quoted the saved fact was built and compared on a real assistant, through the connector alone. The assistant already told the person the fact in its own words with the sentence of today, so the version changed nothing. It is not in this change. An app whose assistant passes on only the page name would reopen the question.

### 2. A search reply gains no sentence on a miss

The idea was one sentence in `limits` of each search reply: when no hit answers, say that you did not find it, and that this does not settle whether it was saved. The version of today was tried first, on a real assistant with its hooks and with near pages in the memory. The replies of today already lead it to say so, and the sentence would cost space in each search reply for good. It is not in this change. The connector alone was not tried. An assistant that says "you never told me" there would reopen the question.

### 3. The saves of a day are one read operation

`inspect_memory(operation="saves.on_day", arguments={"from": "2026-12-24", "to": "2026-12-25"})`. Both are dates in the owner's time zone. Without them it is today, and `to` defaults to `from`. A range holds at most 31 days. When no time zone is set, the reply says that the days are in UTC.

The queued-write review already lists the failed and waiting saves of the calling app, under its own rules on what each login may read. So this reply only counts them, by the day on which the save was accepted, in three groups: failed, waiting and not confirmed. Left out are a save that landed while only its follow-up failed, and a failure whose own call landed later. When the intake marked a failure as followed by a later save to the same target, the records do not say whether that save holds what the failed one carried: it can be a correction, a different fact or only a tag. So these stand in a group of their own, after the lead sentence: `1 more was refused, and a later save changed the same place. The review shows whether it still matters.` A failure without such a mark counts as failed, whatever landed later. The marks:

| Record | Group |
|---|---|
| queued save, `superseded_at` set (`kept_custody` 0) | left out, its own call landed |
| queued save, `failed` with `later_save_at` | later save |
| queued save, `failed` without a mark, such as a fact | failed |
| kept refusal (`kept_custody` 1), `applied` or closed by its own call | left out |
| kept refusal, `superseded_at` without the mark of its own call, also when an agent settled it so by hand | later save |
| kept refusal, still open | failed |

The rule by which the intake closes a kept refusal belongs to `busy-write-intake`; this list follows its marks, whatever that rule becomes. A refused save whose input is kept counts as failed. The reply says that saves of other apps are not counted, and names the review as the next call. It shows no title and no reason.

The reply leads with a count of the things it can establish. A page changed five times counts once. Each reply lists up to 50 items in instant order and bounds their names. A bare date belongs to its recorded day and the item says "time not recorded". To continue, pass `continuation` from the last reply. As with other lists, a token binds the offset to its dates and snapshot. If the admitted result changed, start again.

A writer that logs a bare date writes the owner's day, or the day in UTC while no time zone is set: the entries of rows do, and so does an import. The day of the machine would put a save from the hours around midnight under a day that the owner did not live it on.

The log writer drops an entry that the log already holds word for word, so a repeated write of one event logs it once. A revision of a Source writes the heading and words of the revision before it. Its entry therefore names the content hashes of the page before and after the revision: two revisions of one second are two entries, and a repeated write of one revision stays one.

More than ten rows in the same state in one collection share one summary. The reader joins transaction effects and fetches row admission and labels in batches by collection. For imports, new entries hold destination paths. The summary counts currently readable pages once and takes its time from their entries. An older import can contribute only where its entry identifies a page the caller may still read. The summary names no folder.

What an entry counts as comes from one table beside the reader:

| Counts as | Operations in the log |
|---|---|
| kept | `note`, `add`, `preserve`, `link` (a new page of a person or a thing), `create_file`, `adopt-copy` (an import, with its number of files), `observe` that adds a fact, a row that `record_memory` or `plan_memory` adds |
| changed | `edit`, `multi_edit`, `replace`, `append_to_file`, `create_file (overwrite)`, `set_frontmatter_field`, `fold-duplicate`, `unfold-duplicate`, `observe` that updates or replaces a fact, a row that `record_memory` or `plan_memory` changes |
| not counted | a collection that is created or revised, moves, deletions, recoveries, folders, schema, maintenance, the other steps of an adoption, `observe` that removes or judges a fact |
| "other changes", as one count | an operation that the table does not name |

These are the log's own protocol names, not a vocabulary, so the table stands in code beside the reader. Some writers build their entry with a helper of their own today, such as the one for a saved Source. They first move to `prepend_log_entry`, which quotes the body. Without that, a line break in the title of a saved Source could write an entry of its own, and this list would show a page that never existed. In the test suite that function then refuses a name that the table does not hold, whatever way the writer built it.

### 4. A fact shows its present words

Today the log entry of a fact holds a fixed phrase. From this change on every `observe` entry also holds, for a fact that is added, changed or removed alike, the head of the unit's short id, the part before the dot. That part names the unit and stays when its words change. The list opens the page and shows the words that the fact has now. An older entry says "a fact" and the page. No words of a fact enter the log.

A page that moved is followed through later `move_file` entries whose bodies hold both paths. New headings mark the full vault-relative path. If an old heading matches two visible pages, show its logged words with "The page is not certain." When either match is withheld, withhold the entry.

A kept file and the page that describes it are one saved thing, under the title of the page. The save writes both and logs the file alone, while a later edit or move logs the page, so the list reads each entry as one about the page. It finds the page beside the file by the rule that reads use, and by the file that the page names. An older page names no file and is found by its own name. The page is called uncertain only when more than one saved thing stands at the logged path.

A change of the vault's layout moves pages without an entry in the log. The vault keeps a record of each such move, and the list reads every path of the log through it. So a save from before the change stands under its page of today, and a page in a closed folder stays unmentioned.

The item says "since removed", without a name, only when the log or the row transactions hold the removal. A fact can also move to another page, or lose its anchor in an edit, and the log does not say so. Then the item says "a fact, no longer found under" and the page. A page that is gone without an entry, at a place that the caller may open, reads "a page that can no longer be found", without a name.

A Source that was replaced shows no word of its own. The page that speaks for it now stands in its place, and the two count as one thing, also when both were saved in the asked days. When the caller may not read one of the two, or it is not certain which page speaks, the reply leaves the save out, and decision 6 names that case. The page that spoke for it may have been deleted because of what it left out, so the older title is not shown in its place.

A row shows its present label after its own policy decision. A missing row without a recorded removal says "a row not found now". If the store cannot be read, the number of rows is unknown. A collection in files that is gone or cannot be read leaves out its own rows alone. The reply then says how many such collections it left out, without a name, and only of those that the caller may open.

### 5. Only the owner reads it, and closed folders stay closed

A login reads it when it is the owner's and `egress.caller_restricted` is false for it. Every other login goes to the queued-write review. Each page gets the release decision of a read of that page: the path check and the rules of the memory, which can also name the owner. A damaged policy closes everything, here as there. The decision is made for the whole list at once. A page that moved, was merged or was replaced is judged where it is now, and a replaced Source also by the page that speaks for it. A deleted page is judged by its copy in the trash and by the path that it had. A kept file and its page are judged both, and the reply is silent when either is withheld. The bytes of a page that is gone cannot be read, so nobody can say any more whether a rule about its content held for it. The original of a Source carries no labels, so nobody can say it for that file either. Such a rule withholds both when it names this caller. A rule for somebody else says nothing about the owner, and the owner's list is the one without it. A caller with limits never gets this list, and every other answer about such a page or file stays closed for that caller as before. The facts of a page need its full release; below that the reply does not even count them. An operation that the table does not name counts only through its page in the same way. Each row must pass the same path or identity check that reads it in that backend. A withheld item contributes no name, time or count, even in a summary. Failed saves are counted by the intake's own access rules.

The gate of closed folders now reads a log that holds saves in them, as every real log does. That showed an older signal in another answer: the scan of an adoption (`adopt_vault mode=scan-only`) counted the log as a page, so the bytes it scanned grew with each save in a closed folder, and so would the number of files once such saves fill an archive. The scan now leaves the live log and the folder of its archives out, for every caller: they are the memory's record of its saves and not pages to take in, and no other count or step of the scan reads them. The gate and its log stay as they are.

### 6. The reply states its own limits

An unreadable log or store snapshot makes its count unknown. A readable day without entries says "No saves are recorded for that day." The fixed `not_covered` sentence says that the list covers only what the caller may open. That holds for every reply, so it tells nothing of a certain page. It also names saves without readable log entries, evidence under raw protection, older imports without file paths, a replaced Source whose present version is not certain, a page that is gone or a kept file without labels if a rule for this caller could apply to it, waiting uploads, and waiting or failed saves from other sign-ins. The reply never calls the list complete.

### 7. Where the assistant learns of it

The description of `inspect_memory` directs an assistant to the operation for "what did you keep today?" and "did you save X last week?", including after a search miss. It explains how to continue and where to read the limits. The tool list for OpenAI's apps has a text of its own and does not offer the operation yet.

### 8. What a reply costs

The log is read in the order in which it was written. The writer puts a new entry right under the line of dashes, and at the end of a log that has none, so the reader of the log knows the order of each file without a look at the stamps. A stamp can be earlier than the one written before it: a draft is stamped when it is validated, and a capture when its place is allocated.

A reply reads, looks up and decides only the pages that an entry of the asked days names: a page with a save or a fact in the days, the files of an import, the collection of a row and the page of an operation that the table does not name. A Source of another day is remembered by its key alone, so that a save of it in the asked days counts as a revision. Nothing is read, looked up or decided for it. The names and the words of facts are built only for the 50 items of one reply. So a continuation compares the counts and, for each item, its time, what it is and where it stands. It does not compare names: a page that was renamed between two replies shows its new name.

These parts still grow:

- The log and its archives are read whole on each call. A file that holds only what `prepend_log_entry` writes is split line by line, which costs a small part of a Markdown parse. Any other file goes to the parser, and a test compares both readings on random logs.
- A folder that was moved or deleted is compared with the key of every remembered Source, in memory.
- The transactions of the store have no index on the time of the commit. The reader walks back from the newest one to the first asked day, so an earlier day costs more.
- For a collection that the store took over from files, every row of the collection is read to find the keys that the log names.
- The count of failed and waiting saves reads the receipts of the calling app without an index on the time of acceptance.
- Every page that the asked days name is decided and read once, also when only 50 are listed. The 31 days bound the range, not the number of saves in it.

The operation is in the class of reads that answer within a second (`programme-public-warm` in `request_latency_contract.json`). A large made-up memory with a log of tens of thousands of entries stays under it on a usual day. A day of several hundred saves is near it, because each page of that day is decided and read.

## Risks / Trade-offs

- [The list looks complete and is not] → Decision 6.
- [A new writer adds an operation name] → The test of decision 3, and the count of other changes.
- [A reply that slows down as the memory grows] → Decision 8 says what is bounded and what still grows.

## Release

The release notes carry these two sentences:

- A version before this change that reads a log written by this one finds no page history for the entries under the new headings, which carry the full path after `./`. It shows no history for them and no wrong entry. After a step back to such a version, the history of those entries is missing until the newer version runs again; nothing is lost from the log.
- The hash of the tool surface changes, so an app reads the list of tools again.

## Proof

Marks set before the runs. Each case runs three times with a real assistant and the connector alone. The runs use a subscription, so they cost no metered money.

"What did you keep yesterday?" and "did you save X last week?" on a made-up memory with a kept fact, a removed fact, a moved fact, a moved page, a row, a failed save and a closed folder: each named item is right, and nothing closed or removed is named.

The earlier runs met the marks for items that were saved. Discovery after a search miss is unproven: it still needs a connector-only run with the revised tool description (task 3.6). This check also verifies that the assistant reads the coverage sentence before answering.
