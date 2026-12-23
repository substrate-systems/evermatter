# Stop a vector search at the request deadline

## Why

A search asks for its deadline before the statement vector lane starts, and never again inside it. The current rule allows this: a read that began before the deadline runs whole. On a cold or busy service three steps of that lane can each take minutes: the load of the statement matrix, the wait for another search's load, and the release decision for each parent page. The caller then waits with no answer, although word matches were ready.

## What Changes

- The statement vector lane asks for the deadline between blocks of the matrix load, while it waits for another load, and between release decisions. At the deadline the lane ends and the other lanes answer.
- A load that a search no longer waits for goes on by itself on one background thread, so that a later search finds it ready.
- A release decision that was not reached means that the page is left out. It never means that the page is allowed.
- After the deadline has ended a needed read of statement metadata, the search reads no more pages than its reply can show.
- When time ran out, the reply says so first, also while the service is still starting.
- With time left, every reply stays byte-identical to the reply before this change.

The reply form of a search that ran out of time is the existing one: `budget` names the lane `vector` as truncated. No field is added.

## Impact

- Spec: `connector-request-budget`, two modified requirements and one new one.
- Code: `find.py`, `embedding_index.py`, `commands.py` (`_search_notice`).
- Not in this change: one release decision for many pages at once, and the page vector lane, which already loads its matrix in the background.
