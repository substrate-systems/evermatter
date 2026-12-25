# Find words that stand inside Records rows

## Why

A person asks about something by its name, and the only place that holds the name is a row of a Records collection. Recall never compares the words of a turn with rows. It reaches a collection by the collection's own title, alias or declared claims, and then serves its newest rows. So "Do I own a Zorblex cable?" misses the inventory row "Zorblex USB cable", and the agent answers that memory holds nothing. A collection with no date to order by, and more rows than a small scan bound, serves no rows even when the turn names it.

## What Changes

- Recall looks up the words of the turn in the names and short text values of store-held Records rows, through a derived word index.
- A collection is reached when a row holds a distinctive word of the turn, in whatever field, or two of its words that few rows hold together. The `records` block serves the matching rows and says which words matched. The summary counts them as found.
- In a collection that the turn reached another way, rows that hold the turn's words come before the newest rows, also where the collection is too large to be read by date.
- The index is a separate file that can be deleted and rebuilt. No save waits for it. A short pass after a commit keeps it current, and recall only reads it.
- When the index is behind, the reply says that words inside some Records were not checked and names the call that checks.
- Words alone bring at most two collections. When rows hold a word and the reply shows none of them, because too many hold it, a further collection holds it or its rows were not read, the reply names the word, at most two lists that hold it, and the query that finds the rows. The lists are examples: whenever it names one, it says that further lists may hold the word. It says when there are more such words than it names, and it does not say that nothing matches.
- The setting `EVERMATTER_RECALL_RECORD_WORDS` switches all of this. It is `off` by default, and recall then answers as before and builds no index. Switching it on is a later step.

## Capabilities

### Modified Capabilities

- `context-activation`: recall reaches Records collections by words inside their rows and serves the matching rows first.
- `vault-skills`: a collection that only words reached does not displace the pointer at the skill catalogue.

## Impact

The change adds one module for the index. It changes how `records_digest` chooses collections and rows, what `recall_summary` counts as found, and adds a read by row id to `records_rows`. While the setting is on, an engine without the lookup must hand the recall to Python, which is a requirement with its own task. The Rust engine needs the same change before the setting is switched on by default. No stored row, manifest or tool schema changes. An older release ignores the index file.

Only the unrestricted owner gets the lookup, and only while the setting is on. Every other caller gets today's reply.

Out of scope, each a possible next step:

- `search_memory` still does not search rows and still says so.
- Collections kept in files, derived collections and collections above the row bound are not indexed. The reply says so when it found nothing.
- Long text in rows is not searched.
- Matching by meaning. The lookup compares words and their stems only.
