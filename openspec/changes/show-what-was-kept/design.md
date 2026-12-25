## Context

A search can show that something is there. It cannot show that it is absent: other words or another language hide a thing that was saved. It also seldom comes back empty, because the hybrid search returns the nearest pages without a floor. So a sentence for the empty search alone would hardly ever appear.

Three records hold saves by time:

- `log.md` and its archives, one entry for each logged write of a page. `vault.read_operation_log` reads them all, but returns no body. The body says whether a fact was added or removed, where a page moved from and which row a file collection changed. A caller who may not write the log leaves none, and neither does a file under raw protection. A bare local date stands in place of the time in some entries.
- The store's transactions on rows, each with its time. A collection kept in files logs its rows in `log.md` instead, with a bare date.
- The write intake, with the saves that failed or wait. `review_memory(mode="queued-write")` lists them for the caller who may read them.

Nothing joins them by day, and no reply names a kept fact by its words.

## Goals / Non-Goals

**Goals:** a person hears what was kept when it is kept, can ask later what was kept on a day, and never hears a guess as a fact.

**Non-Goals:** better ranking; the app that made a save; a claim that something was never saved.

## Decisions

### 1. The sentence quotes the saved fact

For an observation whose words a call stored (added, inserted, updated, or written in place of an older one; not one that it only judged, moved or removed), the base sentence is `Saved in <path>: "<text>"`, with the verb that the call has today. The text comes from the unit in the stored leaf result, so a replay gives the same sentence. A link reads by its label, or by the name of its page. A text of more than 160 characters ends at a word with "…". Every other write keeps its sentence, also a note whose body holds facts.

A replay needs the same request, so its caller sent these words. A reply from which the release filter takes the page holds no quote. A preview, a save that waits and a save with an unknown outcome have no such sentence, as today.

### 2. A search reply says what to do when no hit fits

Only the assistant can see that hits came back and none of them answers. So each search reply on the public tools carries one sentence in `limits`, which the connector's opening rules already tell the assistant to follow: when no hit answers, say that you did not find it, that this does not settle whether it was saved, and never say that they did not tell you. The server adds it after the read, so both engines give it. The sentence "Found N matches." stays.

The sentence costs some 200 characters in each search reply, for good. So a prototype runs against the old reply first, on real assistants (proof 2). Without the gain that the proof names, this decision leaves the change and nothing of it is built.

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

The reply leads with one sentence that counts things, not calls: `On 25 December: 3 notes, 12 facts, 2 files and 6 rows kept, 4 pages changed. 1 save of this app failed.` A page that was changed five times counts once. Then come at most 50 items, newest first, each with its time (or "time not recorded"), its kind and a name. More than ten rows of one collection stand as one item with their count, and so do all entries of imports in the range, with their files summed. That item names no folder. Its number counts the files as they were filed in these days, also those closed or deleted since, because an entry of an import names no single page. The reply says so. The reply says how many items it left out.

What an entry counts as comes from one table beside the reader:

| Counts as | Operations in the log |
|---|---|
| kept | `note`, `add`, `preserve`, `link` (a new page of a person or a thing), `create_file`, `adopt-copy` (an import, with its number of files), `observe` that adds a fact, a row that `record_memory` or `plan_memory` adds |
| changed | `edit`, `multi_edit`, `replace`, `append_to_file`, `create_file (overwrite)`, `set_frontmatter_field`, `observe` that updates or replaces a fact, a row that `record_memory` or `plan_memory` changes |
| not counted | a collection that is created or revised, moves, deletions, recoveries, folders, schema, maintenance, the other steps of an adoption, `observe` that removes or judges a fact |
| "other changes", as one count | an operation that the table does not name |

These are the log's own protocol names, not a vocabulary, so the table stands in code beside the reader. Some writers build their entry with a helper of their own today, such as the one for a saved Source. They first move to `prepend_log_entry`, which quotes the body. Without that, a line break in the title of a saved Source could write an entry of its own, and this list would show a page that never existed. In the test suite that function then refuses a name that the table does not hold, whatever way the writer built it.

### 4. A fact shows its present words

Today the log entry of a fact holds a fixed phrase. From this change on every `observe` entry also holds, for a fact that is added, changed or removed alike, the head of the unit's short id, the part before the dot. That part names the unit and stays when its words change. The list opens the page and shows the words that the fact has now. An older entry says "a fact" and the page. No words of a fact enter the log.

A page that moved is followed through the later `move_file` entries, whose bodies hold both paths.

The item says "since removed", without a name, only when the log or the row transactions hold the removal. A fact can also move to another page, or lose its anchor in an edit, and the log does not say so. Then the item says "a fact, no longer found under" and the page. A page that is gone without an entry reads "a page that can no longer be found", without a name.

A row shows its present label. A row that is gone counts as removed.

### 5. Only the owner reads it, and closed folders stay closed

A login reads it when it is the owner's and `egress.caller_restricted` is false for it. The release filter itself is no such test: inside a read of the store it filters the owner too. Every other login gets the refusal that names the queued-write review, which serves each caller its own saves. Each path passes `access.outside_excluded`, because the caller's view alone does not hide an excluded folder from the owner. An excluded page is not named and not counted. A failed save has no page to check, which is one more reason to give only its count.

### 6. The reply states its own limits

It says which record could not be read, and gives no count for that record. It says that a login that may not write the log leaves no entry there, when the memory has such logins, and that files under raw protection are not listed. A bare date counts as the day that was written. It never says that nothing was saved, that something did not reach the memory, or that nobody tried. On a day without items it says "No saves are recorded for that day."

### 7. Where the assistant learns of it

The opening rules of the connector are full, so no rule goes there. The sentence of decision 2 names the operation once it exists, for a login that may call it. The description of `inspect_memory` names it for questions such as "what did you keep today?" and "did you save X last week?".

## Risks / Trade-offs

- [Each search reply grows] → One sentence, kept only if real assistants answer better with it.
- [The list looks complete and is not] → Decision 6.
- [A new writer adds an operation name] → The test of decision 3, and the count of other changes.
- [A long range on a large log] → The log is read whole, as today for its other readers. Its time on a large made-up memory is measured before the merge.
- [An assistant leaves the quote out] → The proof counts what the person reads.

## Proof

Marks set before the runs. Each case runs three times on the old and three times on the new version, over the same hours, with a real assistant and the connector alone. The runs use a subscription, so they cost no metered money.

1. The saved fact's words reach the person in at least 9 of 10 saves with `add_observation`.
2. Two questions whose answer is in no page, while near pages exist, and one whose answer is there in other words. Decision 2 stays when the new version keeps it open in at least 5 of 6 answers and in at least 3 more than the old one, never says that it was not saved or not told, and gives the fact that is there in 3 of 3 without needless doubt.
3. "What did you keep yesterday?" and "did you save X last week?" on a made-up memory with a kept fact, a removed fact, a moved fact, a moved page, a row, a failed save and a closed folder: in every run each named item is right, and nothing closed or removed is named.
