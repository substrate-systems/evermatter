## Context

A statement that a person wants forgotten stands in many places: the page, every earlier version of it, recaps, rows and their history, the bin, saves in waiting, logs, receipts, search data and saved originals.
`sources.erase` removes one whole captured Source.
It works only in a file-mode vault, only for a Source that was signed up for erasure when saved and only when nothing refers to it.
A note, a recap, a row or a single sentence cannot be removed with it.
Its progress that survives a cut-off, its report per place and its cleaning of search data are worth reusing.

Facts of the present code that shape the design:

- The record store checks a collection's history before it writes: from a verified watermark in a warm handle, from the first event in a cold one (`collection_store/history.py`, `verify`). Reasons and old values are part of what it checks (`_event_material` and `_effect_material` there). Blanking words therefore stops the next cold write.
- History tables refuse `UPDATE` and `DELETE` by trigger (`collection_store/schema.py`, `_append_only_triggers`).
- Page history binds each entry to the content hash of the prior page and refuses a mismatch (`compiled_history.py`, `_admitted_entry`).
- The store refuses a program older than its schema version (`collection_store/schema.py`, `compatibility_ids`).
- The log folder can lie outside the program state folder (`logging_config.py`).

## Goals / Non-Goals

**Goals:**

- One way to forget a statement, in every stored place, that the person confirms once.
- Every place that keeps the words is named. No place is left out in silence.
- A cleaned record store stays verifiable and writable.

**Non-Goals:**

- Cleaning collections that still keep their rows as files. Their history is chained through the activity log too.
- Changing the inside of a saved document, picture, recording or export.
- Reaching backups, exported files, another program's history of the folder, the chat that an assistant's app keeps, or other devices.
- Deciding whether the person said yes. That stays with the assistant.
- Removal by a helper who is not the owner. That needs its own design.
- A list of forbidden words.
- The restart latch and the count of older memories of `erase-captured-source-in-store`.

## Decisions

### D1. Three steps: find, choose, remove

Find is read-only. The assistant gives the pages or sentences it knows and up to ten wordings, in every form it can think of.
Choose belongs to the assistant and the person: drop lookalikes, mark the exact sentence, show the rest and the number of files not checked.
Remove is called twice. The first call carries the marks, changes nothing and shows what goes, what stays and what is lost; the person says yes or no to that. The second names that reply and counts as the yes. It cleans first what a chat could be handed, then the copies. It can be cut off and continued.
The server refuses a removal without a list or with a list that a change has overtaken.
This change names no command; the builder names it in piece 1.

The answer may be no stronger than this: the words are gone from the places that were marked and, as whole words, from those that the program cleans itself, and a text with no link to those pages, which says the same in other words, could still be there and was not read. The same is said of the rest of a long file that was shown by entry.

### D2. The search reads files, not a list of places

A list of places goes out of date, so find walks every file in the memory, program state and log folders, and in the assistants' helper folders in the user's cache when they are on the same computer; otherwise the answer names `helper files on your other computers`.
A saved title becomes a file name with dashes (`vault.py`, `slugify_title`), so each wording is also compared in that form.
The list of texts to read holds every text that a link ties to a found page, because the server cannot judge other words and the assistant can. It comes in parts of fifty.

The order is by what can be lost. Pages, versions, record stores, saves, replies and logs are read first, then every other file, and last what the program can build again, which includes the search and graph tables that a store keeps beside its rows. One large search file would otherwise use up the time of a call, and the answer would be that the words were not found.
A call to an assistant has a time limit, and a hosted owner has no command line, so the next call goes on from the last place read, also inside a long file. A text can be read before the page that it links to is found, so the last call ties the texts to all pages found in the run; what it carries from call to call are ids and hashes, because a path can be made of the words. Where that is lost, as at a restart, the reply says to start again.
What can be built again is one place, left at its first hit. A removal builds it again or cleans it where the cut places fed it, not by the wordings, so a page about another name stays findable.
The found list has a limit in bytes as well, because one page with many versions makes a reply that no assistant can take. The page is shown in full, because it may say the same in other words. An earlier version, a row or a recap shows the passage around the words, and what else it says beyond the shown pages goes to the list of texts to read. A log or an export shows the whole entry, and the reply says that the rest was not read for other words, because nobody can read it all. Whatever is marked to go whole is fetched in full first, or by every entry with the words where an original is longer than one reply, because D12 rests on the person having seen it.

### D2a. Compared, but not shown

The state folder also holds sign-ins, private keys and tokens, and a reply goes to a hosted assistant. Leaving those files out would make "reads every file" untrue, and a list of secret words in the search would go out of date. So the module that owns a store declares which field, or which file, is not for a reply; find compares it all the same, and the answer gives the place and its kind. It compares by whole words only: whoever may ask as often as they like could otherwise find out a key letter by letter from what is a hit and what is not. The reply says that a longer word there can be missing. Entries of another memory and files that nobody vouches for are never shown either, so the same holds for them.
Page reading refuses more than secrets: it refuses page versions, receipts and the store's copy by their own paths. Those have rules of their own here and are shown and cleaned. The rule is for what is left, such as the settings of a version control tool or of an editor's plugin, which often keep a token and which page reading does not always refuse, and folders that the owner has closed.
The entries of another memory in a log or a store of replies are not shown either. The caller owns the computer account, but the assistant of one memory was never given the words of another. Most of those entries name no memory today. With one memory on the computer they can only be its own. Two services can use two state roots and still share the folder of replies, so that folder is asked as well. With several, the person learns that a shared place holds these letters and decides whether to clean it.

While a folder is closed, a text is shown only when its page is known and stands in an open one. An old path in a log or a save proves nothing: the page may have moved since, or another page may stand there now. Pages keep the paths that they left, so those are asked too. What stays unknown, such as a kept version of a page that is gone, is named without its text. The owner who needs to see it opens the folder again for a moment, or marks the place whole where it is a save or another thing that may go whole. An open folder can be read by every assistant that uses the memory, from the next call on, so the reply says that before the owner chooses. With no closed folder nothing of this applies.
A folder that is closed or protected against writing is also a folder that no command changes, and a removal is no exception: the owner has said so in a file of their own, and a yes in a chat does not take that back. Its files stay, are named before the yes, and go after the owner has lifted the protection.
The name of a file in a closed folder can say as much as its text, so a reply gives the closed folder only.

### D2b. What no search can promise

Words can be stored in more spellings and packings than a search can know. It reads what this program writes and the usual forms of others, and counts what visibly cannot be read. For the rest every finished reply says that such words can be missing, instead of a claim that holds only until somebody finds one more form.
A small file can unpack into more than the computer holds, by accident or on purpose. Each file therefore has a share of memory and time; beyond it the file counts as not checked, and the others are still read.

### D3. A removal is its own event in the record chain

For each older event that held the words, the removal event records two check numbers: the old one, and one of what the event holds after the cut.
The checker accepts a named event only if the old number is the named one and the new one fits what is stored. Everything else is proven as before.
The new number is made for the form that the event has now, so a form that reads less would free what the event wrote. A check with a removal therefore holds each named event to a list of what an event of its kind writes, none missing and none more, and refuses a kind that is not on the list. From the side of the rows it proves that each row, version, effect, source, description and retraction has its event. An event of a control kind may still be named, because its reason is the person's own text.
One thing cannot be proven. The own number of an event needs its words, so after a removal nobody can make it again, and somebody who can write the store file could put another complete event in the place of a named one. The numbers of the chain are not signed, so that person could as well make the whole chain anew; a second number for the structure of each event would be a new event format and close only this one way. The inspection of a collection therefore says for how many changes and descriptions its history no longer proves that they are as first saved, and the person hears it before the yes.
In an imported collection the removal event always names the import as well, because the number of the import covers none of the rows that it wrote.
A wrong new number would be stored and would then refuse every later read, so the whole history is checked again before the commit, also where the open store has checked it before.
A second removal from the same old event records another new number, and only the newest is compared.
Current rows need no exception: they are changed first by an ordinary new version with a correct number.

A cut version keeps its stored payload number, and only the removal event carries the number of the cut values.
The next update names the stored number of the version before it (`collection_store/history.py`, `_effect_material`), and a retraction has it in its own number (`_retract_material` there). A new stored number would break both.
A retracted row keeps its values and body in `item_rows`. An ordinary write would revive it, so it is cut in place.
Collection descriptions follow the same rule: the events under one read only its stored number (`_event_material` there).
The current description must fit its number, or the store serves no collection (`collection_store/ownership.py`, `_indexed_declarations`), so it is first changed by an ordinary revision and then cut as an earlier one.
Stored type declarations are the program's own text (`collection_store/types.py`), and field and choice names decode stored rows. Neither is cut; one that holds a wording is named.
The checker release must accept all of this, because it ships first.

The new number covers a fixed list with a format number, never whole table rows, so a later upgrade does not break it.
Values are cut by decoding and encoding again, because typed columns store the length of their values and a plain replacement of letters breaks them.
The new numbers come from a trial cut that is undone; then the event is written while the history is whole, then the real cut follows. The build does this in one transaction.
A long list is split over several receipts.
No row is deleted, so the ban on deleting rows and the links from sources to versions stay as they are.

The same triggers refuse changes (`collection_store/schema.py`, `_append_only_triggers`).
Inside the one transaction the removal takes away the update triggers of exactly the tables it cuts, puts them back from their stored text and checks before the commit that the set is the same.
There is no lasting exception and no weaker trigger.
On a new scratch store the restore, the commit and the next open passed; the program only drops its kept read decisions after such a schema change.

A throwaway trial on very small record stores showed the event form working for plain rows, typed rows, an imported row with its original, two removals in one event, a split list, an upgrade afterwards and the store's copy, and refusing the kinds of tampering that the spec names.
It did not show size, a cut-off halfway, planning collections, or imported collections that brought their own history (old reasons sit in `legacy_event_json`). Those proofs are part of piece 0.

### D4. The checker comes one release before the first removal

The checker is an ordinary step of the record store's version number.
The store already refuses a program older than its number, so no new guard is needed.
The step also closes the way back from the checker release (see Migration Plan).

### D5. Only the sentence goes

Each earlier version is a full copy of the page, so deleting versions would lose unrelated history.
What goes whole, and only when the call marks it so and find showed it in full (the server cannot know what the person saw): a bin entry, a page with its history, an unfinished upload or downloaded link, text read out of media but never applied, and a waiting save or saved document that the person chose to drop and that no derived collection needs.
What goes without being shown is what the memory builds again (search data, views) and lines of the list of past searches.

A stored reply for a repeat is not deleted, because it stops a save from running twice. Its identity stays and its text becomes `removed on request`; a check value that it carries (`source_result_custody.py`) is written again with it.

A failed or kept save is dropped only by the person's own confirmation, which the server sees.
The removal shows the save in full, hands over the existing confirmation (a single-use link, or a local command where no page is served) and counts the save as holding the words until then.
A Cloud cell cannot take that confirmation yet, so the save stays and is named.
A save under way is waited for, or the removal refuses to start.

A captured Source can have a custody record with the number of its text, and other writers may then not move or delete it (`source_custody.py`, `erase_refusal`). Such a record does not mean that it was signed up for erasure (`source_custody.py`, `begin_capture`). It is removed whole where `sources.erase` accepts it; otherwise it stays and is named.

### D6. Numbers that point at old versions

A page version is refused by its reader when its check number does not fit, so the numbers of a cut page's versions are computed again in order.
What pointed at an old number from outside loses it, for the affected pages only: the link proof (`promotion_proof`), the exact earlier text of a recap (`episode_recovery`), a skill's approval (`procedure_approval`) and the proof of an exact imported original (`collection_store/legacy_originals.py`).
A correction receipt keeps the check number of the old text, which no longer matches.

An origin note binds a Source by the number of its whole text, and page history leaves out a version whose note no longer matches (`compiled_history.py`, `_admitted_entry`).
Binding again would rewrite pages, versions and rows that never held the words, with the positions and numbers inside them. The loss is named instead.

### D7. The tool leaves no new copy

A removal writes no page history. Its progress holds places and check numbers, and a memory id or a hash where the path holds a wording.
Commands that change something keep their reply, and some their arguments (`writer_lease.py`). A removal keeps no wording and no shown text there.
The wordings come with every call, so a cut-off run asks for them again.
A governed move appends the old path to the page (`page_lineage.py`, `append_entry`). A rename by removal does not, and takes out older entries with the words.
An old link from outside then finds nothing, which the answer names as lost.
A row's own file keeps its name. The one move that exists for it (`collection_store/filenames.py`) takes all rows of the collection that differ from the naming rule, refuses when a page outside links to one, and writes the old path into a new event.

### D8. Owner only, and one refusal

A refusal that differs by whether the words exist would tell a restricted reader about a page it cannot see.

### D9. What happens in each place

| Place | What is done | Piece |
|---|---|---|
| Pages, titles, links on other pages | Sentence cut. A page marked whole goes with its history, through the bin, because the proof of a deletion compares with that entry until it is finished (`governance/lifecycle.py`, `_placement`); the removal then deletes the entry. The proof keeps the path, so a page with the words in its path first gets another one, in another folder where the folder's name holds them. A new name is one that no proof of a deletion holds, because such a path is hidden for good (`governance/lifecycle.py`, `_compute_tombstoned_paths`). Access rules select pages by path (`governance/membership.py`, `_matches_paths`), so a new path is never more open than the old one; where none is as closed, the old one stays and is named; links to it become plain words or "removed on request". A title or file name with the words is renamed | 2 |
| Sources with a custody record | Never cut. Removed whole where `sources.erase` accepts them, otherwise named | 2 |
| Page history, recaps and their earlier versions | Sentence cut from each version, numbers computed again | 2 |
| Collections that still keep rows as files | Not cleaned. Named; once piece 0 is out, the answer offers to move the collection into the store first | 2 |
| Record store: rows, retracted rows, versions, collection descriptions, reasons, receipts, held entries | Words cut, removal event, then the file is compacted and its journal emptied | 2 |
| Field and choice names, type declarations, folder names, a row's file name, the names of an original that feeds a derived collection and of its page | Not changed. Named. A rebuild finds that original by its logged path (`derived_rows.py`) | 2 |
| Original files of an imported collection inside the store | Words cut, each file's number computed again. An export gives the cleaned file | 2 |
| The store's copy in the memory folder | Written again from the cleaned store | 2 |
| Copies of another computer's store set aside after a conflict (`.foreign-*`) | Not cleaned: they are the only record of what that computer wrote. Named; the person can delete them once the conflict is settled | 2 |
| Store pages, held pages, page journal | As pages. In the journal, reason and path lose the words; `sha256` stays, because the program knows its own files by it (`vault_store/projector.py`, `_facts_for`); trigger as in D3. Cleaned after its followers have passed the entry, because they find old paths there (`vault_store/vectors.py`, `_plan`) | 2 |
| Derived record files, views, history pages | Built again | 2 |
| Archive of converted row files (`.collection-archive`) | Words cut, each file's number in its list computed again | 2 |
| Bin, with its side file | Entry deleted after it was shown | 2 |
| Corrected texts saved by typing | Words cut from the old text too | 2 |
| Waiting, kept and failed saves; refused drafts | Shown in full; the person chooses to save again without the sentence or to drop. A failed or kept save is dropped only by the person's confirmation | 2 |
| Text read out of media but never applied (`media_job_results`) | Shown, result deleted, job closed, file compacted | 2 |
| Stored replies for repeats | Identity stays, text becomes `removed on request` | 2 |
| Search data, meaning data, links map, claims, context lists, sensed model, table values, usage counts, due list | Cleaned, then the search files are compacted | 2 |
| Saved documents, pictures, recordings, exports brought in whole | Never changed inside. The person removes each whole or keeps it, except one that feeds a derived collection | 2 |
| Encrypted copies of originals in a separate store | Follow the original. Where the program may not delete (an object store key that cannot delete versions, `docs/stored-original-replicas.md`), the store is named with who can delete there | 2 |
| Text read out of saved originals, older readings (`*.prior-N.md`), part pages, previews | Follow the original | 2 |
| Faces and voices | Not cleaned. Named with the existing command: `manage_faces`, `remove-speaker` | 2 |
| Unfinished uploads, downloaded links | With the words: shown, then deleted. Without: they expire | 2 |
| Check numbers in the readings list | Stay. They hold no words, but somebody with the file can test a guess | - |
| Activity log and archives, `index.md`, `Sources/index.md` | Date, kind and path stay; title and reason become "removed on request"; in a row entry only the reason. A path with the words follows the renamed page | 3 |
| Correction and import receipts | A correction's reason becomes "removed on request"; a path with the words follows its page | 3 |
| Pointer-write records and their operation maps | Path, reason and link text lose the words, check numbers stay. That write can no longer be reverted | 3 |
| Recap journals | Words cut, numbers computed again; a recap being written reads again | 3 |
| Records of clean-up runs, and recap journals that carry a run's plan | Not cleaned: a run's name and approval come from its exact text. Named | 3 |
| Permission receipts | Not changed; they are the legal trail. A path with the words is named as staying | 3 |
| Review decisions of a page whose text, links or name change | Carried in the write of that page, as `plan_anchor_lifecycle` does (`semantic_writes.py`, `plan_anchor_lifecycle`), because the fingerprint covers the page and a later carry cannot bind the uncut page any more. A new name goes into both paths of `prepared.json` | 2 |
| Reasons of review decisions | Become "removed on request"; the decision stays valid. `decision_hash` covers the reason (`relation_review.py`, `_validate_lifecycle_decision`) and `prepared.json` holds the number of the file's bytes, so both are written again in one batch, or the next edit of the page is refused | 3 |
| Originals that feed a derived collection | Stay, and are named with the collection. Taking one out needs a mark in the import log, new running counts for every later import and a replay of the others (`derived_rows.py`); that is a change of its own | named |
| List of past searches | Lines with the words deleted | 3 |
| Call list, program logs, assistant helper files | Hold no saved text by design; searched, and named if the words are there. Helper files on another computer are named as not searched | 2 |
| Backups, exports, restore leftovers | Not touched; named with their date | 2 |

Each search store has its own cleaner. The removal calls each and waits, also for the sensed model, which otherwise drops a page on a later tick (`sensed_model.py`, `_follow_pages`).
It says `done` only when all have reported, names the open ones until then, and compacts the search files itself.
A builder that read a place before the cut may not publish its result afterwards, as `captured-source-erasure` already requires for a whole Source.

Not removed, and said in the answer: backups, files already exported (on Cloud an export can stay for up to seven days), copies of originals where the program may not delete, histories that another program keeps of the folder (git, sync), the chat itself in the assistant's app, and other devices with their own copy.
The server does not know which devices exist, so it says only that other computers that sync the folder take the change over when they are next on.
No reading reply gives the words from a cleaned place. A place named as not cleaned can still be read; the naming is for that.

Cloud works the same way as a memory that a person runs, except that a failed save cannot be dropped there yet. Where a person cannot restore a backup on their own, a mistaken yes is final.

Until piece 3 ships, the answer names the places of piece 3 that hold the words as still holding them.

### D10. It must not come back

A recap that says "asked to forget that Mira swims" would undo the removal, so the reply tells the assistant not to save what was forgotten.
There is no list of forbidden words. A check on invented forget cases counts how often an assistant still writes it back (task 3.15).
A restore brings back a whole memory. A personal backup restores into a separate directory, and its report says which removals may be back while the present memory can still be asked.

### D11. Order of the pieces

0. The checker, with the proofs that are still missing. No visible change. Ships at least one release before piece 2.
1. Find.
2. Remove from pages, versions, recaps, rows, bin, drafts and search data, with every other line of D9 marked 2.
3. Logs, receipts, journals, past searches, and the word after a restore.

Each piece gets two independent reviews, because it rewrites stored data for good or prepares that.
If the move to the single store is complete by then, only the store paths are built and piece 2 gets shorter.

### D12. Deleted at once after the yes

A confirmed removal deletes at once. The person has just seen every sentence that goes, and a thing that goes whole was shown whole (of a long original, its entries with the words), and a safety copy would be one more place that holds the words.
The guard against a mistaken yes is the list that the person sees before it. What the removal costs belongs to that list, so the losses that will apply are named before the yes and not only after it.

## Traceability

A line passes when every scenario of the requirements in it passes. Acceptance needs every line.

| Rule or acceptance point | Requirement in `statement-removal` |
|---|---|
| No removal locks a memory or opens a gap | A removal is its own event; Stored numbers stay so that neighbour events verify; A retracted row is cut in place; History triggers are lifted only inside the removal; The new check number covers a fixed list; What rests on a removal alone is said; The record history is cut in a set order; The checker ships one release before any removal |
| Only the sentence goes | Only the marked sentence is cut; An unmarked replacement takes whole words only; A marked value that is no text becomes empty; Named things are deleted whole; A Source with a custody record goes whole or stays |
| Numbers stay true or are named as lost | Old numbers stay true or are named as lost; Losses are named before the yes; Origin notes of a cut Source are named as lost; Pointer-write records lose the words and their undo |
| No new copy | Removal leaves no new copy |
| Nobody learns of a page they cannot see | Only the owner with full access finds or removes; A protected folder is not written; A secret is compared and never shown; Another memory's words are not shown |
| No place left out in silence | Finding is read-only and reads every file; What cannot be rebuilt is read first; Find misses nothing without saying so; A closed folder stays closed to find; The ways out of a hidden text are told; A found place left unmarked is named; A long found list comes in parts; A file that cannot be read is counted; Places that cannot be cleaned are named; A secret is compared and never shown; Another memory's words are not shown; Faces, voices and declared names stay and are named |
| Done 1: no reply has the words | No reading reply gives the words back; A stored reply keeps its identity; A removal is done only when every cleaner has reported |
| Done 2: a search finds them only in named places, with the right count | Removal leaves no new copy; Files are rewritten after a cut |
| Done 3: all else letter for letter, lookalike stays | Only the marked sentence is cut; An unmarked replacement takes whole words only; A longer word that stays is named; Removal acts only on what the caller marked in a list |
| Done 4: a cut-off run ends the same | A cut-off removal continues and ends the same |
| Done 5: writing, history, copy, tamper, second removal, later update or retraction, retracted row, description, export | A removal is its own event; What rests on a removal alone is said; Stored numbers stay so that neighbour events verify; A retracted row is cut in place |
| Done 6: planted other words | Findings come as found, to be read and not checked; A long found list comes in parts |
| Done 7: refusals without list, with old list, of a thing not shown in full, as restricted reader | A removal takes two calls; A removal without a current list is refused; A list lasts until the removal is done; Named things are deleted whole, after they are shown; Only the owner with full access |
| Done 8: older program | The checker ships one release before any removal |
| Done 9: waiting save shown first | A waiting save is shown in full before it is dropped; What a closed folder hides can still be removed |
| Done 10: every other place ends as its requirement says | Letters are compared one way; A title or file name with the words is renamed; A new path is never more open than the old one; Some paths with the words stay and are named; A saved original is never changed inside; Copies in a separate store follow their original; The answer claims only what was done; Archived row files and imported originals lose the words; An original that feeds a derived collection stays and is named; Store pages and the page journal are cleaned as pages are; Stored data built from the words is cleaned; A page deleted whole leaves only the proof of its deletion; Logs, receipts and reasons lose only their words; A review decision outlives the removal; A recap journal is cut and its numbers computed again; Forgetting does not write the words back; A restore says which removals may be back |

## Risks / Trade-offs

- A removal cannot be undone. A backup exists only if the person switched it on, and it brings back a whole memory.
- A wording the assistant does not think of, on a page without a link, is missed. The answer says that such texts were not read.
- The server cannot check the person's yes.
- An assistant with full access learns whether a closed folder holds a word, and with many questions more than that. Other replies do not even count what is closed. Here the owner asks for every place that holds a statement, and a place kept silent would make them believe that it is gone.
- A key that is made of words, such as a pass phrase with dashes, can still be guessed word by word by an assistant with full access. Whole words are what a statement is made of, so a stricter rule would hide statements in the settings of other programs.
- The removal event keeps the old check number of each cut event, so somebody with the file can test a guess of what stood there.
- Writing waits while the files are compacted. How long on a large memory is not measured.
- Compaction covers the files that the program writes. Remnants that a file system or a disk keeps are out of its reach.
- A Cloud memory keeps the words in a failed save until it can take a confirmation.
- An old link from outside to a renamed page finds nothing.
- A cut Source hides, in page history, the versions that name it as their origin. The pages themselves stay.
- The alias rationale of the append-only requirement in `command-surface` is shortened so that the modified text does not grow.

## Migration Plan

1. Ship the checker as a step of the record store's version number. No stored data changes its meaning. It needs no entry in `upgrade-barriers-v1.json`: the step lives inside the store file, a restore of the backup from before the upgrade undoes it, and no person has to do anything first.
2. At least one release later, ship find and remove.
3. Rollback from the checker release: every older program refuses the migrated store, also when nothing was removed. The ways out are a newer release or the backup from before the upgrade, which lacks later writes.
4. Rollback from the release that removes to the checker release: safe for the record store only. Everything a removal writes there is readable by the checker release; a removal in progress is finished before going back. A removal itself is not rolled back.

## Open Questions

1. What happens today to an encrypted copy when its original is deleted? Settle in piece 2, before any answer says "removed" for a document.
2. How long do the search through every file and the compacting take on a large memory?
3. Can clean-up runs get a rule of their own later? Until then they are named.
