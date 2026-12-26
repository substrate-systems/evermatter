# Design

## Context

A unit search through an exact category, kind or unit filter (`structured_filters.plan_index_candidates` complete) reads its candidates from `semantic_units` in the order `updated DESC, parent_path DESC, source_order`. With no query and no structured post-filter, the bounded read of "Limited Exact Unit Recall Bounds Parent Work" opens a short leading prefix and expands only when the selected-parent and access checks reject leading candidates. With a keyword query or a post-filter, the read takes the whole plan and filters it before the cut. The cut was `[:limit]`, at most 100, and the reply counted the hits shown.

## Goals / Non-Goals

Goals: an exact count or an honest bound, a call for the rest, every match reachable past 100, no unit twice across pages, work per page independent of the number of matches, and nothing stored changed.

Non-goals: a count or a next page for ranked (hybrid or vector) searches; changing a restricted caller's reply; new indexes.

## Decisions

### D1. Only a search whose order is a key gets a list

The list runs when the unit lane's final order is a key of the stored row: no query (filter-only, recency order), or keyword mode (recency order, superseded units last under `prefer_active`). A hybrid or vector search ranks every eligible unit of an exact plan, so a count would be the whole category, and its order has no key to continue from. It keeps its reply.

### D2. A page is a keyset seek

A `more` value carries the key of the last unit shown: `(demoted, updated, parent_path, source_order)`. The bounded read passes `(updated, parent_path, source_order)` to the store, which adds `(u.updated, u.parent_path, u.source_order)` after that key in its own order to the same WHERE, on the same snapshot. It reads `page_size + 1` eligible units, expanding as the bounded read does, so the extra unit says whether more follow. A whole-plan read (keyword query, post-filter) cuts the units after the key from its complete list. A keyset seek never repeats a unit. A unit saved since the first page with a key before the cursor is not shown, and the page says so (D5).

### D3. The total is a catalogue count, exact only when checked

The bounded read's first statement also runs `COUNT(*)` over the same candidate WHERE, released parents only, on the same snapshot. That SQL is a deliberate superset: it proposes by raw label, and the page's selected interpretation, the navigation, recall and access checks, and prose carriers may reject a candidate. So the count is no fewer than the matches, and the reply says `total_exact: false` and "up to N". It is exact (`total_exact: true`) when the read reached the end of the list and the memory did not change since the first page, and always on a whole-plan read, which checks every candidate.

### D4. The `more` value

Lower-case base32 of a JSON object with prefix `ul1.`, not compressed, so a port writes the same bytes (the exact format is D7 of `page-through-search-results`): a digest of the request (query, filters, categories, kinds, scope, mode, limit, purpose, temporal and preference fields), the position, the memory's revision and the cursor key. Lower-case base32 keeps it url-safe and out of the egress credential scrubber's mixed-case rule. It is not signed: it holds only the key of a unit the owner was already shown, so a forged value can only start the owner's own list at another point, as `list_directory`'s cursor does. Decoding refuses a body that would decode to more than 8192 bytes before it decodes it, refuses a value that is not the exact bytes the encoder writes for the cursor it carries, and refuses a malformed, nested or oversized payload with `INVALID_CONTINUATION`.

### D5. A save between pages is said

The value carries a digest of the recall scope's freshness triple, which moves with every save in the searched scope. A continued page read at another revision sets `list_changed`. The first line adds "The memory changed since the first page, so a match saved or edited since then may be missing.", and `next_action` says to search again without `more`. The mark stays for the rest of the walk.

### D6. The first line is an outcome

`user_summary` is a sentence the agent can repeat: "Found 25 of 172 matches.", "Showing matches 26 to 50 of 172.", "Found 24 matches." The call for the next page is `next_action`, a move of the same shape as every other (`state`, `say`, `tool`): `more_results` while a `continuation` follows, the state a ranked page shares, and `list_changed` on a last page after the memory changed.

### D7. Who gets the list

Only `search_memory` (`op_ask_memory`) asks for it, and only for an unrestricted caller with no governed projection runtime. A restricted caller's `more` keeps the content-free refusal it had. The `find` tool keeps its reply. The owner exception to the governed continuation refusal, for this list's value and a ranked page's alike, is one modified requirement in `page-through-search-results`. A relation, person or dimension check on the hits, or a dimension grouping, changes which hits stand after the lane, so those searches keep their reply.

## Rejected alternatives

- **Read every eligible unit and count it.** Exact, but each page opens every matching parent: the work grows with the matches and breaks the bound of "Limited Exact Unit Recall Bounds Parent Work".
- **A fingerprint of the whole ordered list in the value.** It needs that whole list on every page, the same cost.
- **Offset paging.** A save between pages shifts every offset after it, so a unit repeats or vanishes without a word.
- **A count and a next page for ranked searches.** The fused ranking of an exact plan covers the whole category, so the count misleads, and a ranked order has no stable key. The change `page-through-search-results` gives ranked searches, these included, a next page without a count.
- **Counting exactly in SQL.** The candidate SQL is a superset by design. An exact count would interpret every candidate parent, the cost this change avoids.
- **A new index on `semantic_units.updated`.** It would speed the sort of a large category, but it changes the stored schema, which this change does not do.

## Risks / Trade-offs

- "Up to N" can overstate the matches when the page checks reject candidates the count could not see. The last page corrects it, and `total_exact` says which.
- A unit edited ahead of the cursor between pages is missed. The page says so, and a fresh search finds it.
- The value is unsigned. It reveals and grants nothing the owner did not already see.

## Migration

None. Nothing stored changes, and a `more` value from before this change did not exist for these searches.
