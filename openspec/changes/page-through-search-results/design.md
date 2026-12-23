# Design

A unit search in exact order (an empty query, or keyword mode) knows every eligible unit before it cuts a page, so it can count them; the separate change `list-every-unit-filter-match` gives it `total`. Every other search ranks candidates from bounded lanes. A deeper pool can always rank one more hit, so it has no true total; this change gives it a next page and an honest first line. Both apply only to an owner's unrestricted `search_memory` call. `op_find` learns that it serves `search_memory` from a context flag that `op_ask_memory` sets, so the legacy `find` tool and other in-process readers keep their replies. A restricted caller gets nothing new: what a withheld page would add to a page boundary is content it may not see. A caller under a read view gets nothing new either, because `search_memory` refuses `more` under a read view.

## D1. How page k+1 is produced

Page one is the search exactly as it runs today, at the caller's limit. Every later page runs the same request at one fixed depth, `POOL_DEPTH` = 100, the largest limit one search may ask for, and cuts its page from that deep ranking with the page-one hits taken out. The `more` value carries a 48-bit digest of each page-one hit, the position in the deep ranking, a digest of that ranking and the digest of the last hit shown.

So page two never repeats a page-one hit, even where the shallow page-one ranking and the deep ranking disagree, and every hit of the deep ranking that page one did not show appears on exactly one later page while the vault stands still. Later pages are cuts of one ranking at one depth.

Rejected: re-run the ranking at depth `(k+1) * limit` and skip the first `k * limit` by position. Candidate pools and the rerank prefix grow with the limit, so each depth is a different ranking; skipping by position repeats some hits and drops others, with no way to tell. Rejected: carry every shown id in the value. It grows with each page, up to the whole pool, and agents copy it into each call; only page one comes from a different ranking, so only its hits need carrying. Rejected: compute page one at the deep depth too. Every first page would pay for the deepest search, and the first page that agents read today would change.

## D2. Stability and a changed vault

The deep request is identical on every continued page, so it is served from the find cache while the vault is unchanged, and an uncached run ranks the same snapshot the same way. The order is not re-sorted: the first page's order stays as it is, and a tie-breaker added only to later pages would disagree with it. Instead the value carries a digest of the deep ranking. A continued page recomputes it. Unchanged, it serves exactly the next slice. Changed (a save, a lane that was warming, any non-determinism), it resumes after the last hit shown, else at the position, marks `list_changed` and leads with "The ranking changed since the previous page, so a match may repeat or be missing." A change between page one and page two needs no mark: page two skips page one's hits by identity, so nothing repeats and nothing that page one did not show is out of reach.

Rejected: a vault generation number in the value. It flags every save anywhere, also ones that move nothing in this ranking.

## D3. Where the pool ends

The deep ranking holds at most `POOL_DEPTH` hits. When a continued page reaches its end, no `continuation` is minted. If the ranking was full (it held `POOL_DEPTH` hits before other lanes joined), more may match beyond it: `more_may_match` stays true, the first line says that this search cannot show more of them, and `next_action` suggests narrowing the query or adding a filter. If it held fewer, the line says "these are the last.", unless the deep run lost part of its ranking (a lane warming or failed, a stopped scan, a deadline): its end then proves nothing, so `more_may_match` stays true and the line says more may match. A first page whose size already reaches `POOL_DEPTH` has no deeper pool, so a full one says the same pool-end outcome and carries no `continuation`.

Rejected: a depth of 300, the rerank scorer's hard maximum. It needs a private depth past the public limit cap, and each continued page would cost up to three times the heaviest search a caller may ask for today. For a ranked search, narrowing is the better tool past that depth.

## D4. The first line is an outcome; the call is the next action

The first line is a sentence an agent can repeat to the user as is. The call that fetches more, or the advice to narrow, goes in `next_action`, the reply's one move, which names the tool and says what to pass.

- A page that is not full keeps "Found N matches." and no new key: the list was not cut.
- A full first page: "Found 15 matches; more may match."
- A continued page: "Found 15 more matches, 16 to 30; more may match.", then "Found 12 more matches, 31 to 42; these are the last." or, at a full pool's end, "Found 20 more matches, 81 to 100; more may match, but this search cannot show more of them."
- A continued page with nothing left: "Found no more matches after the first 30."
- `next_action` is `more_results` ("More may match. Call search_memory again with the same arguments and more set to this reply's continuation for the next 15.") while a `continuation` exists, and `narrow_search` at a full pool's end. It carries no `args`: the next page takes the search's own arguments, which the reply does not repeat. After a changed ranking, `more_results` adds "To start over, search again without more."
- The media move outranks the paging move: when a page shows a picture or a recording, showing it is the move, and the next page stays one call away through `continuation`, which the first line says exists. A page with nothing to show gets the paging move. The order is fixed in one place, `read_next_action.state`, for a ranked page and a unit list alike.
- An empty first page keeps `search_miss`, a unit list's `total: 0` included. Only a continued page past the last match (`offset` above zero) gets no move.

The line never states a total. A full page is the only signal: a page shorter than its limit ran out of ranked candidates, so it holds every match the ranking found.

Rejected: the call in the first line. Agents repeat the first line to the user, and a tool instruction is not an outcome.

## D5. Bounded work and the value

Each continued page costs one search at the largest public limit, which any caller may already ask for, plus digests of at most 100 hits. The depth is a constant, never read from the value; a position past the end clamps to the end. A caller's rerank bound below the depth is raised to the depth on a continued page, because `find` refuses a bound below its limit.

The value is versioned (`rp1.`), zlib-compressed JSON spelled in lower-case base32, because the egress credential scrubber replaces mixed-case base64 runs and would leave the agent nothing to send back. The decoder refuses a value longer than 4096 characters, inflates at most 8 KiB through a bounded decompressor and refuses one that would inflate further, and treats a `RecursionError` from a nested payload as an edited value. It is not signed: it carries only digests of hits the owner was shown and a position in the owner's own ranking, so a forged one starts that ranking at another point and reaches nothing new. A digest of the request (query, filters, scope, limit, mode, ranking switches, `explain`, pack and result level) binds it to one search. A value from another search is refused with "This more value continues a different search." and a remediation to send the same arguments as the first call; an edited or truncated one with "more is not a value that search_memory returned."

Rejected: signing the value with a server key. It would add key custody and rotation for a value that grants no access.

## D6. What keeps its reply

The governed projected path keeps its own continuation contract. Restricted callers, the legacy `find` tool, passage results (`result_level="passage"`, served by passage evidence) and searches whose page a later step cuts (a pack, a person filter, a dimension check or grouping, or an exact scan stopped at its bound) keep "Found N matches." or their own notice.

## Risks

- The release gate runs after the cut on a continued page. `annotate_hits` both decides release and cuts to the page, and its notices take result slots; running it over the whole deep ranking would put notices for hits on other pages into this one. So a hit that release withholds shortens its page without a backfill. The cursor counts it, so no later page repeats or shows it. For an owner's unrestricted call only floors (a tombstone, a content floor) and borrowed-page refusals withhold, so the cost is a short page, not a disclosure. Moving the gate before the cut needs `annotate_hits` to release without cutting and to scope its notices to the page.
- A degraded deep run says more may match at its end, also when nothing more matches. It errs toward one more search, not toward a false "these are the last".
