# A read finds what a name means

## Why

A caller often has a name that is nearly right: the folder of a collection instead of its title, a title in another spelling, the start of a long title, the link of a row or the id of an episode. Each of these was refused, and the refusal named nothing that the caller could send next.

## What Changes

- A query of Records or Planning by a name that no collection has as its title also takes the exact name of one collection's folder, and a title or a folder name that differs only in case, spaces, hyphens or underscores. A minus before a number and a dash at the end count, so `Freezer at -18` is not `Freezer at 18`.
- A page read takes a title that differs in the same way, a page path without its `.md`, and the folder of a skill.
- The reply says which collection or page was read for such a name.
- A shortened title, a missing word or another ending is still refused. The refusal names up to three of the nearest titles, and each of them works in the next call. Pages that share one title are named by their paths too.
- A page read opens the row that a row link names, and the newest recap of an episode id.

## What stays

- An exact name always wins. Saves, edits, moves and deletions resolve names as before.
- Only what the caller may see is read, counted or named. A withheld page, collection, row or recap is answered as one that does not exist.
- A title lookup inside one collection (`find_title`) keeps the exact name of that collection.
- The published tool schemas and descriptions do not change.

## Impact

- `collection_refs.py`, `collection_store/runtime.py`, `record_governance.py`, `page_names.py`, `commands.py`, `plan_memory.py` and `writer_lease.py`.
- The Rust read engine no longer refuses a page or a query by a name that it does not find. It leaves these to Python, so that the two cannot disagree. People never saw those refusals of the engine.
- The extra work falls on a name that nothing has. For a page it compares each title of the index in memory, with at most 0.25 seconds for titles that only resemble the name, and opens no other page. For a collection it lists the visible collections once.
- No stored data changes. A revert of the code undoes the change.
