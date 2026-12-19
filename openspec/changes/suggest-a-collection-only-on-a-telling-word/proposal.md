## Why

When a page is saved, Evermatter may suggest one Records collection for it. The suggestion compares the page's words with the words that each collection claims. Most suggestions that rest on shared words alone are wrong.

Three causes produce them:

- **Every repeated row value becomes a claim word.** A status such as "verified" and a supplier's name count like a word that the owner declared for the collection.
- **"Distinctive" is measured across collections, not across pages.** A word that a minority of collections claims passes, even when a large part of the vault's pages hold it.
- **"Strong" needs too little.** One value of a key with three fields is enough, and so is any text in the form of a date or a link.

A wrong suggestion sends the agent to a collection that the page has nothing to do with. The review list keeps each one open, so the right ones drown.

## What Changes

- A suggestion from shared words needs a **subject signal**: a word of the collection's title or declared claims that few pages hold, or every key value of one row.
- Words from row values still add coverage. They no longer give the signal.
- `strong` from shared words needs every key value of one row. The form of a value no longer counts.
- The page counts come from the search index that the vault already keeps. No new index and no stored-data change.
- Saving, the audit and the served review list use the same rule, so an old wrong suggestion leaves the list when it is next served.

A declared `claims.match` works as before. Recall keeps its own use of the router unchanged.

## Capabilities

### Modified Capabilities

- `command-surface`: the Records routing hint needs a subject signal, and four short requirements define it.

## Impact

- Code: `collection_claims.py` (the rule), `due_state.py` (a target carries the collection's own words and its rows' keys), `semantic_writes.py` and `audit.py` (pass the page counts), and a read of page counts in the search index.
- People: fewer suggestions after a save and a much shorter review list. Some right suggestions also go when a collection declares no telling word. Declaring one brings them back.
- Undo: revert the change. Nothing stored changes.
