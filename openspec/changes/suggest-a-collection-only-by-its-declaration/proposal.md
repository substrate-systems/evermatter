## Why

When a page is saved, Evermatter may suggest one Records collection for it. There are two ways to a suggestion:

- **A declaration.** The collection's manifest says which pages belong to it, in `claims.match`.
- **Shared words.** The page's title and tags share words with the collection's title, declared words or repeated row values.

Words cannot decide membership. A supplier's page shares the supplier's name with a purchases collection. A note about a parcel shares "verified" with any collection whose rows have that status. The suggestion names a collection that the page has nothing to do with, and an agent that follows it files a wrong row. The review list keeps each such suggestion open, so the right ones drown.

A partly held declaration has the same fault in one case. A decision note about a product is suggested for that product's list of name ideas, although its category says that it is a decision.

## What Changes

- A saved page gets a suggestion only from a collection that declares `claims.match`. Shared words alone suggest nothing.
- A declaration that holds in part still counts, but only when the page is **silent** about the rest. A failure note that lost its project still reaches the incident collection. A page that states another category does not.
- The audit, the review list and the grouped question about old pages use the same rule. Old entries that rested on words leave the list.
- A collection that declares no `claims.match` reads as `unknown` in coverage, with no count. Today it can read as complete.
- The Records guidance says when to declare `claims.match` for a new collection.

Recall still uses words to find a collection for a turn. A wrong lead there is context for one answer, and nothing is filed from it.

## Capabilities

### Modified Capabilities

- `command-surface`: the Records routing hint follows declarations only.
- `attention-queue`: an unreflected observation and the grouped entry follow the same rule.
- `records`: coverage of a collection without a declaration is unknown.

## Impact

- Code: `collection_claims.py` (one rule for a saved page, one for a turn), its callers in `semantic_writes.py`, `audit.py` and `due_state.py`, the coverage report in `record_governance.py`, and the failure-shaped gate in `records_disposition.py`, which no route reaches any more.
- People: far fewer suggestions, and a short review list. A collection without a declaration gets no suggestion. The agent still files rows there by its own judgement, under the standing capture rules.
- This change builds on the text of `declare-collection-capture-methods`. That change archives first.
- Undo: revert the change. The next recompute brings the old entries back.
