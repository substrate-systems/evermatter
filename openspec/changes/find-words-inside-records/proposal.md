# Find words that stand inside Records rows

## Why

A person asks about something by its name, and the only place that holds the name is a row of a Records collection. Recall never compares the words of a turn with rows. It reaches a collection by the collection's own title, alias or declared claims, and then serves its newest rows. So "Do I own a Zorblex cable?" misses the inventory row "Zorblex USB cable", and the agent answers that memory holds nothing. A collection with no date to order by, and more rows than a small scan bound, serves no rows even when the turn names it.

## What Changes

- Recall looks up the words of the turn in the rows of store-held Records collections, through a derived word index.
- A collection is reached when one of its rows is named by a distinctive word of the turn, or holds two of the turn's words with one of them distinctive. The `records` block serves the matching rows and says which words matched.
- In a collection that the turn reached another way, rows that hold the turn's words come before the newest rows. They are read by row, so the size of the collection no longer matters.
- The index is a separate file that can be deleted and rebuilt. A background worker keeps it current from the store's own change log. No write waits for it.
- When the index is behind, building or missing, the reply says that words inside Records were not fully checked and names the call that checks.

## Capabilities

### Modified Capabilities

- `context-activation`: recall reaches Records collections by words inside their rows and serves the matching rows first.

## Impact

The change adds one module for the index and one worker. It changes how `records_digest` chooses collections and rows, and adds an optional row list to `records_rows`. It changes no stored row, no manifest and no tool schema. An older release ignores the index file.

Only the unrestricted owner gets the lookup. Every other caller gets the block as it is today.

Out of scope, each a possible next step:

- `search_memory` still does not search rows and still says so.
- Collections kept in files are not indexed. The reply names them as unchecked, as it does today.
- Matching by meaning. The lookup compares words and their stems only.
