# Page through search results

## Why

An agent that searches memory with `search_memory` cannot tell a cut page from a complete answer, and cannot fetch what lies past the first page of a ranked search:

- The first line says "Found N matches." and counts only the hits it returns. A search with limit 2 says "Found 2 matches" when many more match, and agents repeat that number to the user as the answer.
- An owner's `more` argument is refused on a ranked search, so the next page cannot be fetched.

## What Changes

The decision: **a ranked search that was cut says so without a fake total, and continues page after page to its deepest pool.**

- An owner's ranked `search_memory` search (a text or meaning search at page, unit, mixed or auto level, including a hybrid or vector unit filter search, which has no true total) leads a full page with "Found 15 matches; more may match.", carries `more_may_match` and a `continuation`, and puts the call that fetches the next page in `next_action`.
- Later pages cut one fixed-depth ranking without the hits already shown. Once that ranking is used up, the last page says that no further ranked matches can be fetched, and `next_action` suggests narrowing the query or adding a filter.
- A page that holds every match keeps "Found N matches." and its reply keys do not change.
- A `more` value is bound to the search that returned it, and its decoder bounds the work a hostile value can cause. One from another search, or an edited one, is refused with `INVALID_CONTINUATION` naming what to keep the same.
- Restricted callers, the governed projected path, the legacy `find` tool and passage results keep their current replies.

The complete, counted list of a unit filter search in exact order (an empty query or keyword mode) is the separate change `list-every-unit-filter-match`. The two fit together: a search gets `total` only where its order is exact, and every other `search_memory` search that was cut gets this change's ranked next page. This change holds the one modification of "Governed Find Continuations Are Surface-Equivalent": its owner exception covers the value of either kind, and `list-every-unit-filter-match` refers to it.

## Capabilities

### Modified Capabilities

- `command-surface`: `search_memory` accepts an owner continuation that it minted, states a cut ranked page as an outcome without a total, and pages through the ranked list.

## Impact

`src/evermatter/ranked_paging.py` (new), `src/evermatter/commands.py` (`op_find` wiring and the reply's first line), `src/evermatter/read_next_action.py` (the paging moves), their tests and one user note. Nothing stored changes: no schema, vocabulary, index or saved data. The published tool schemas and descriptions do not change: `more` already exists and typed replies publish no output schema.

The `search_memory` reply changes, so this merges after the reply freeze that keeps the Rust port in parity, and the Rust search ports the new keys (`more_may_match`, `offset`, `list_changed`, `continuation`), the first lines and the `next_action` states `more_results` and `narrow_search` with a parity case.
