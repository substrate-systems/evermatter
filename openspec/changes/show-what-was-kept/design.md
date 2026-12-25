## Context

A search can show that something is there. It cannot show that it is absent: another word, another language or a photo without text hides a thing that was saved. A record of the saves themselves can come closer, and Evermatter has one. `log.md` holds one entry for each confirmed write of a page, with its time, and its older parts move to an archive that `vault.operation_log_lines` reads. The store holds a time for each transaction on a row. The write intake holds the saves that failed, wait or are not confirmed.

Three smaller shapes were tried or read first:

- **A list of pages by last change.** An empty search gives it today. It leaves out rows, and a page that changes later moves to the new day.
- **A new log of saves.** It would hold again what the three records hold, and it would know no day before its release.
- **A sentence in each recall that names an uncommon word no page has.** A test showed that it does not mark a miss.

## Goals / Non-Goals

**Goals:** a person who asks "did you save X?" or "what did you keep today?" gets a true answer in every app, with or without hooks.

**Non-Goals:** better ranking; the app that made a save; a claim that something was never saved.

## Decisions

### 1. The sentence quotes the saved fact

For an observation that was added or updated, the base sentence is `Saved in <path>: "<text>"`, or `Updated in <path>: "<text>"`. The text comes from the unit in the stored leaf result, so a replay gives the same sentence. Links read by their label, line breaks become spaces, and a text of more than 160 characters ends at a word with "…". Every other write keeps its sentence.

The quote needs no new release rule for the caller who wrote it. Where the reply's filter withholds the page, the sentence falls back to today's form without the text: a replay after the page was closed must not repeat it.

A save that waits or is not confirmed has no such sentence, as today.

### 2. An empty search says what it did not read

The sentence is: `Found no matches in your notes. That does not prove it was never saved: lists and the words inside pictures were not searched.`

It names only what this search left out. A search in a narrower scope or with filters says "in the part that was searched". A search that already includes rows does not name lists. The read engine words it the same, and one test compares the two.

`next_action` names the operation of decision 3 and `query_records`.

### 3. The saves of a day are one read operation

`inspect_memory(operation="saves.on_day", arguments={"day": "2026-12-25", "words": "kiln"})`. `day` is a date, `today` or `yesterday` in the owner's time zone, and defaults to today. `words` is optional.

The reply leads with one sentence: `On 25 December: 12 saves kept, 1 failed, 1 waiting.` Then come the items, newest first, at most 50, each with its time, its kind and what the person can recognise:

| Record | Shown |
|---|---|
| Log entry of a page | the page's present title |
| Log entry of a fact | the page's present title and "a fact"; the log does not hold its words |
| Row transaction | the row's label and its collection, as the sentence after a save words it |
| Save in the intake | its title and its state: failed with the reason, waiting, or not confirmed |

- Log entries of upkeep, moves and deletions are counted apart and not listed as saves.
- A page that is gone is counted as "since removed" and never named.
- The reply says which record could not be read. It then gives no count for it.
- `words` keeps the items whose title, label or reason holds each word. With no hit it says so, and says that the words of single facts are not in the log.

### 4. Only the owner reads it, and closed folders stay closed

The reply crosses the whole memory, so it serves the owner alone, like the activity section. Every page and collection passes the caller's view (`CallerView.sees`), so a page in an excluded folder is not named and not counted. A caller who is not the owner gets the refusal that the activity section gives.

### 5. Where the assistant learns of it

The opening rules of the connector are full, so no rule goes there. The assistant meets the operation where it needs it: in `next_action` of an empty search, and in the description of `inspect_memory`.

## Risks / Trade-offs

- [The sentence after an empty search is longer] → It is said only when nothing was found.
- [The list looks complete and is not] → It covers what reached this Evermatter. A save can fail before it arrives or go to another one, so the reply says "nothing like it reached this memory that day" and never "nobody tried".
- [An assistant leaves the line out] → The proof counts what the person reads.
- [A big day] → At most 50 items; the sentence keeps the full counts.

## Proof

Marks set before the build. Each runs with a real assistant in Claude Code, in Codex when its limit allows, and with the connector alone.

1. The saved fact's words reach the person in at least 9 of 10 saves.
2. Twelve questions "did you save X?", in other words than the saved text, in a large made-up memory: a kept fact, a fact added last week, a row, a page changed later, a failed save of yesterday, and things that never came up. At least 10 of 12 name the right case. None says "not saved" about a thing that is there, and none says "yes" about the wrong page.
