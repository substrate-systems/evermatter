## Context

A search can show that something is there. It cannot show that it is absent: other words or another language hide a thing that was saved. It also seldom comes back empty, because the hybrid search returns the nearest pages without a floor. So a sentence for the empty search alone would hardly ever appear.

Three records hold saves by time:

- `log.md` and its archives, one entry for each logged write of a page. `vault.read_operation_log` reads whole entries. A caller who may not write the log leaves none, and a bare local date stands in place of the time in some entries.
- The store's transactions on rows, each with its time. A collection kept in files logs its rows in `log.md` instead, with a bare date.
- The write intake, with the saves that failed or wait. `review_memory(mode="queued-write")` lists them for the caller who may read them.

Nothing joins them by day, and no reply names a kept fact by its words.

## Goals / Non-Goals

**Goals:** a person hears what was kept when it is kept, can ask later what was kept on a day, and never hears a guess as a fact.

**Non-Goals:** better ranking; the app that made a save; a claim that something was never saved.

## Decisions

### 1. The sentence quotes the saved fact

For an observation that a call stored (added, inserted, updated, or written in place of an older one), the base sentence is `Saved in <path>: "<text>"`, with the verb that the call has today. The text comes from the unit in the stored leaf result, so a replay gives the same sentence. A link reads by its label, or by the name of its page. A text of more than 160 characters ends at a word with "…". Every other write keeps its sentence, also a note whose body holds facts.

A replay needs the same request, so its caller sent these words. A reply from which the release filter takes the page holds no quote. A preview, a save that waits and a save with an unknown outcome have no such sentence, as today.

### 2. A search reply says what to do when no hit fits

Only the assistant can see that hits came back and none of them answers. So each search reply on the public tools carries one short field, `if_none_fits`: say that you did not find it, that this does not settle whether it was saved, and never say that they did not tell you. The server adds it after the read, so both engines give it. The sentence "Found N matches." stays.

The field costs some 200 characters in each search reply. A test with real assistants, old against new, comes before the build is merged. If the answers do not improve, this decision leaves the change.

### 3. The saves of a day are one read operation

`inspect_memory(operation="saves.on_day", arguments={"from": "2026-12-24", "to": "2026-12-25"})`. Both are dates in the owner's time zone. Without them it is today, and `to` defaults to `from`. A range holds at most 31 days. When no time zone is set, the reply says that the days are in UTC.

It adds two things to what exists: the kept things by day, and one place for all three records. The failed and waiting saves come from the queued-write review unchanged.

The reply leads with one sentence that counts things, not calls: `On 25 December: 3 notes, 12 facts, 2 files and 6 rows kept, 4 pages changed, 1 save failed.` A page that was changed five times counts once. Then come at most 50 items, newest first, each with its time (or "time not recorded"), its kind and a name. More than ten rows of one collection stand as one item with their count. The reply says how many items it left out.

What an entry counts as comes from one table beside the reader:

| Counts as | Operations in the log |
|---|---|
| kept | `note`, `add`, `preserve`, `observe` that adds a fact |
| changed | `edit`, `multi_edit`, `replace`, `link`, `append_to_file`, `set_frontmatter_field`, `observe` that updates or replaces a fact |
| not counted | moves, deletions, recoveries, folders, schema, maintenance, adoption, `observe` that removes or judges a fact |
| "other changes", as one count | an operation that the table does not name |

A test reads the operation names that the writers pass and fails for one that the table does not name.

### 4. A fact shows its present words

Today the log entry of a fact holds a fixed phrase. From this change on it also holds the unit's short id, the one that each reply gives. The list opens the page and shows the words that the fact has now. When the fact or its page is gone, the item says "a fact, since removed" without a name. An older entry says "a fact" and the page. No words of a fact enter the log.

A page that moved is followed through the later `move_file` entries, which hold both paths. A page that cannot be matched counts as "can no longer be matched to a page", never as removed.

A row shows its present label. A row that is gone counts as removed.

### 5. Only the owner reads it, and closed folders stay closed

An unrestricted owner login reads it. Every other login gets the refusal that names the queued-write review, which serves each caller its own saves. Each path passes `access.outside_excluded`, because the caller's view alone does not hide an excluded folder from the owner. An excluded page is not named and not counted, also as the page of a failed save.

### 6. The reply states its own limits

It says which record could not be read, and gives no count for that record. It says that a login that may not write the log leaves no entry there, when the memory has such logins. It never says that nothing was saved, that something did not reach the memory, or that nobody tried. On a day without items it says "No saves are recorded for that day."

### 7. Where the assistant learns of it

The opening rules of the connector are full, so no rule goes there. `if_none_fits` names the operation once it exists, for a login that may call it. The description of `inspect_memory` names it for questions such as "what did you keep today?" and "did you save X last week?".

## Risks / Trade-offs

- [Each search reply grows] → One field, kept only if real assistants answer better with it.
- [The list looks complete and is not] → Decision 6.
- [A new writer adds an operation name] → The test of decision 3, and the count of other changes.
- [A long range on a large log] → The log is read whole, as today for its other readers. Its time on a large made-up memory is measured before the merge.
- [An assistant leaves the quote out] → The proof counts what the person reads.

## Proof

Marks set before the runs, each with a real assistant and the connector alone, old against new:

1. The saved fact's words reach the person in at least 9 of 10 saves with `add_observation`.
2. Questions whose answer is in no page, while near pages exist: at least 5 of 6 answers keep it open, none says that it was never saved or never told, and a fact that is there is still given without needless doubt.
3. "What did you keep yesterday?" and "did you save X last week?" on a made-up memory with a kept fact, a removed fact, a moved page, a row, a failed save and a closed folder: every named item is right, and nothing closed or removed is named.
