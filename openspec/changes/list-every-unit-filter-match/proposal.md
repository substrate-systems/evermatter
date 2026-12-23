# Proposal

## Why

An owner who asks for every unit of one category ("all my goals") gets the first `limit` units and a first line that counts only the lines returned. Nothing says that more exist, the page cannot continue past 100, and an agent that wants the rest has no call to make. A list of 172 matches reads as a list of 25.

## What Changes

- An owner's `search_memory` search whose hits are units through an exact category, kind or unit filter, with no query or in keyword mode, gives a complete list:
  - the reply carries `total` and `total_exact`. The first line counts the matches in all ("Found 25 of 172 matches.", or "of up to 172" while the count is the store's count of candidates);
  - when more remain, `continuation` holds a `more` value, and `next_action`, a move with state `more_results` like a ranked page's, names the call for the next page;
  - every match can be fetched page after page, past 100. Each page keeps the 100-hit cap;
  - a continued page carries `offset`. When the memory changed since the first page, it carries `list_changed` and says that a unit saved or edited since then may be missing;
  - a `more` value from another search, or one that `search_memory` did not return, is refused with `INVALID_CONTINUATION`, naming what to send.
- A page seeks after the last unit shown, in the catalogue's own order. The work per page does not grow with the number of matches, and the bound of "Limited Exact Unit Recall Bounds Parent Work" holds for each page.
- Hybrid and vector searches get no count; an owner's one pages as a ranked search (change `page-through-search-results`, which also holds the owner exception to the governed continuation refusal). Restricted callers, the governed projected path, the `find` tool, and searches with a relation, person or dimension check on the hits keep their reply.

## Capabilities

### Modified Capabilities

- `find-recall-efficiency`: the bounded exact unit read also serves a continued page, seeking after its cursor. The count of the list's candidates is one catalogue statement.
- `semantic-unit-retrieval`: the complete list of an exact unit filter search and its reply contract.

## Impact

- Code: `src/evermatter/unit_listing.py` (new), `find.py`, `lexstore.py` (a keyset seek and a count on the unit query), `commands.py`.
- Replies: `search_memory` gains `total`, `total_exact`, `offset`, `continuation`, `list_changed` and `next_action` on these searches. A `more` value was refused on them before.
- Nothing stored changes: no table, column, index, schema number or vocabulary entry.
- Merge after 1 January: `search_memory` reply shapes are frozen until then for parity with the Rust read path.
