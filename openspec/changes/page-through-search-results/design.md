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

The value is versioned (`rp1.`), JSON spelled in lower-case base32, because the egress credential scrubber replaces mixed-case base64 runs and would leave the agent nothing to send back. It is not compressed, so a port can write the same bytes (D7): a page of 99 hits makes a value of about 2,100 characters. The decoder refuses a body that would decode to more than 8 KiB before it decodes it, and treats a `RecursionError` from a nested payload as an edited value. It is not signed: it carries only digests of hits the owner was shown and a position in the owner's own ranking, so a forged one starts that ranking at another point and reaches nothing new. A digest of the request (query, filters, scope, limit, mode, ranking switches, `explain`, pack and result level) binds it to one search. A value from another search is refused with "This more value continues a different search." and a remediation to send the same arguments as the first call; an edited or truncated one with "more is not a value that search_memory returned."

Rejected: signing the value with a server key. It would add key custody and rotation for a value that grants no access.

## D6. What keeps its reply

The governed projected path keeps its own continuation contract. Restricted callers, the legacy `find` tool, passage results (`result_level="passage"`, served by passage evidence) and searches whose page a later step cuts (a pack, a person filter, a dimension check or grouping, or an exact scan stopped at its bound) keep "Found N matches." or their own notice.

## D7. Frozen values for a port

A port checks itself against these values; `tests/test_search_token_vectors.py` asserts each of them byte for byte, so a change of format fails there. Every input is invented. A `more` value is its prefix, `ul1.` or `rp1.`, then a body. The body is the payload written as Python's `json.dumps(payload, sort_keys=True, ensure_ascii=True)` writes it: keys in code point order, `", "` between items, `": "` after a key, no space inside brackets, every character above U+007E as a lower-case `\uXXXX` escape (a surrogate pair above U+FFFF), and integers in decimal. Those ASCII bytes are encoded in RFC 4648 base32, the `=` padding is dropped, and the letters are written in lower case. Nothing is compressed or signed. A decoder refuses a body that would decode to more than 8,192 bytes before it decodes it, and accepts only a canonical value: after its type checks it rebuilds the cursor and requires that the cursor, encoded for the request digest the value carries, gives back the value byte for byte. So an upper-case letter, padding, a last character that sets a bit past the payload's last byte, other separators, whitespace, keys out of order, an extra, duplicate or defaulted key (`"c": 0`), a number in another form (`"v": true`, `"v": 1.0`), a needless or upper-case `\u` escape, a character left unescaped, UTF-16 and a byte order mark are each refused as an edited value. `tests/test_search_token_vectors.py` holds a vector of each.

A request digest is the first 16 hex of the SHA-256 of the request fields as JSON with sorted keys, compact separators and UTF-8 text. A ranked request adds `pack`, its ranking switches and `"paging": "ranked"` before the digest.

| Request fields | Digest |
|---|---|
| `{"query": "", "categories": ["finding"], "limit": 2}` | `a056bd2a4534e6c6` |
| `{"query": "café 港口", "limit": 15}` | `33b692fd1c1df588` |
| `{"categories": ["finding"], "widen_categories": true, "limit": 100}` | `0dfc43348e4bfa91` |
| ranked: `{"query": "harbor", "limit": 2}`, `pack` false, `graph` true, `rerank` and `rerank_max_candidates` null, `explain` false | `a54ceca71187fdb8` |

A complete list's tokens, all for the request `a056bd2a4534e6c6`:

| Cursor | Payload | Token |
|---|---|---|
| position 2, revision `0123456789abcdef`, after `[0, "2026-03-01", "Insights/Harbor tide log.md", 0]` | `{"a": [0, "2026-03-01", "Insights/Harbor tide log.md", 0], "g": "0123456789abcdef", "p": 2, "r": "a056bd2a4534e6c6", "v": 1}` | `ul1.pmrgcir2ebntalbaeizdamrwfuydgljqgercyibcjfxhg2lhnb2hgl2imfzge33seb2gszdfebwg6zzonvscelbagbosyibcm4rduibcgaytemzugu3doobzmfrggzdfmyrcyibcoarduibsfqqce4rchiqceyjqgu3gezbsme2dkmzumu3ggnrcfqqce5rchiqdc7i` |
| position 4, revision `0123456789abcdef`, after `[0, "2026-03-01", "Insights/Naïve café — 港口 notes.md", 3]` | `{"a": [0, "2026-03-01", "Insights/Na\u00efve caf\u00e9 \u2014 \u6e2f\u53e3 notes.md", 3], "g": "0123456789abcdef", "p": 4, "r": "a056bd2a4534e6c6", "v": 1}` | `ul1.pmrgcir2ebntalbaeizdamrwfuydgljqgercyibcjfxhg2lhnb2hgl2omfohkmbqmvthmzjamnqwmxdvgaygkojalr2tembrgqqfy5jwmuzgmxdvguzwkmzanzxxizltfzwwiirmeazv2lbaejtseoraeiydcmrtgq2tmnzyhfqwey3emvtcelbaejyceoragqwcaitsei5caitbga2tmytegjqtinjtgrstmyzweiwcaitwei5caml5` |
| position 100, revision `fedcba9876543210`, after `[1, "0000-00-00", "Patterns/Dockside mooring checklist.md", 12]`, changed | `{"a": [1, "0000-00-00", "Patterns/Dockside mooring checklist.md", 12], "c": 1, "g": "fedcba9876543210", "p": 100, "r": "a056bd2a4534e6c6", "v": 1}` | `ul1.pmrgcir2ebntclbaeiydambqfuydaljqgarcyibckbqxi5dfojxhgl2en5rww43jmrssa3lpn5zgs3thebrwqzldnnwgs43ufzwwiirmeaytexjmearggir2eaysyibcm4rduibcmzswiy3cme4tqnzwgu2dgmrrgarcyibcoarduibrgaycyibcoirduibcmeydkntcmqzgcnbvgm2gkntdgyrcyibcoyrduibrpu` |
| position 3, revision `0123456789abcdef`, after `[0, "2026-02-11", "Insights/Quay sighting notes.md", 1]`, tier 1 | `{"a": [0, "2026-02-11", "Insights/Quay sighting notes.md", 1], "g": "0123456789abcdef", "p": 3, "r": "a056bd2a4534e6c6", "t": 1, "v": 1}` | `ul1.pmrgcir2ebntalbaeizdamrwfuydeljrgercyibcjfxhg2lhnb2hgl2rovqxsidtnftwq5djnztsa3tporsxgltnmqrcyibrluwcaithei5cairqgezdgnbvgy3tqolbmjrwizlgeiwcaitqei5camzmearheir2eargcmbvgzrgimtbgq2tgndfgzrtmirmearhiir2eaysyibcoyrduibrpu` |
| position 7, revision `0123456789abcdef`, after `[0, "2026-01-04", "Insights/Naïve café — 港口 notes.md", 42]`, changed, tier 0 | `{"a": [0, "2026-01-04", "Insights/Na\u00efve caf\u00e9 \u2014 \u6e2f\u53e3 notes.md", 42], "c": 1, "g": "0123456789abcdef", "p": 7, "r": "a056bd2a4534e6c6", "t": 0, "v": 1}` | `ul1.pmrgcir2ebntalbaeizdamrwfuydcljqgqrcyibcjfxhg2lhnb2hgl2omfohkmbqmvthmzjamnqwmxdvgaygkojalr2tembrgqqfy5jwmuzgmxdvguzwkmzanzxxizltfzwwiirmea2dexjmearggir2eaysyibcm4rduibcgaytemzugu3doobzmfrggzdfmyrcyibcoarduibxfqqce4rchiqceyjqgu3gezbsme2dkmzumu3ggnrcfqqce5bchiqdalbaej3ceoragf6q` |

A ranked hit's digest is the first 12 hex of the SHA-256 of its identity: `u`, a NUL and the unit ref for a unit; `v`, a NUL and the path for a dataset value; else `p`, a NUL and the path. A ranking's fingerprint is the first 16 hex of the SHA-256 of its hit digests joined by newlines.

| Identity | Digest |
|---|---|
| `u` NUL `u-harbor-1` | `01966628f369` |
| `p` NUL `Insights/Naïve café — 港口 notes.md` | `627929219ab3` |
| `v` NUL `Records/Harbor deliveries/rope.md` | `79d47aaf857e` |
| fingerprint of the three, in that order | `a354cb8bbd634f18` |

A ranked page's tokens, all for the request `a54ceca71187fdb8`:

| Cursor | Payload | Token |
|---|---|---|
| seen `01966628f369627929219ab3`, position 0 | `{"a": "", "f": "", "p": 0, "r": "a54ceca71187fdb8", "s": "01966628f369627929219ab3", "v": 1}` | `rp1.pmrgcir2earcelbaejtceoraeircyibcoarduibqfqqce4rchiqceyjvgrrwky3bg4ytcobxmzsgeobcfqqce4zchiqcembrhe3dmnrshbtdgnrzgyzdoojshezdcolbmizselbaej3ceoragf6q` |
| seen `01966628f369`, position 2, fingerprint `9cf5c8d43636feac`, after `79d47aaf857e` | `{"a": "79d47aaf857e", "f": "9cf5c8d43636feac", "p": 2, "r": "a54ceca71187fdb8", "s": "01966628f369", "v": 1}` | `rp1.pmrgcir2eardoolegq3wcylgha2tozjcfqqcezrchiqceoldmy2wgodegqztmmzwmzswcyzcfqqce4bchiqdelbaejzceoraejqtknddmvrwcnzrge4doztemi4celbaejzseoraeiydcojwgy3deodggm3dsirmearhmir2eayx2` |
| seen `627929219ab379d47aaf857e`, position 1, fingerprint `105653023726b6cc`, after `01966628f369`, changed | `{"a": "01966628f369", "c": 1, "f": "105653023726b6cc", "p": 1, "r": "a54ceca71187fdb8", "s": "627929219ab379d47aaf857e", "v": 1}` | `rp1.pmrgcir2eardamjzgy3dmmrymyztmojcfqqceyzchiqdclbaejtceoraeiytanjwguztamrtg4zdmyrwmnrselbaejyceoragewcaitsei5caitbgu2ggzldme3tcmjyg5tgiyryeiwcaittei5cairwgi3tsmrzgiytsylcgm3tszbug5qwczrygu3wkirmearhmir2eayx2` |
| seen `01966628f369627929219ab379d47aaf857e`, position 0 | `{"a": "", "f": "", "p": 0, "r": "a54ceca71187fdb8", "s": "01966628f369627929219ab379d47aaf857e", "v": 1}` | `rp1.pmrgcir2earcelbaejtceoraeircyibcoarduibqfqqce4rchiqceyjvgrrwky3bg4ytcobxmzsgeobcfqqce4zchiqcembrhe3dmnrshbtdgnrzgyzdoojshezdcolbmiztoolegq3wcylgha2tozjcfqqce5rchiqdc7i` |
| seen `79d47aaf857e`, position 42, fingerprint `a354cb8bbd634f18`, after `627929219ab3` | `{"a": "627929219ab3", "f": "a354cb8bbd634f18", "p": 42, "r": "a54ceca71187fdb8", "s": "79d47aaf857e", "v": 1}` | `rp1.pmrgcir2eardmmrxhezdsmrrhfqwemzcfqqcezrchiqceyjtgu2ggyrymjrginrtgrtdcobcfqqce4bchiqdimrmearheir2eargcnjumnswgyjxgeytqn3gmrrdqirmearhgir2eardoolegq3wcylgha2tozjcfqqce5rchiqdc7i` |

The tie expansion digest (`relate-signals-and-widen-search`) is the first 16 hex of the SHA-256 of `[asked, added, sorted reasons]` as JSON with the default separators and UTF-8 text. The count of categories cut off is not part of it.

| Asked | Added, with reasons | Digest |
|---|---|---|
| `finding` | none | `2cea6f8c38c55b35` |
| `finding` | `sighting`: "a kind of finding" | `3d86387d96094d9c` |
| `goal` | `vision`: "related to goal" | `5dfd2da741854fac` |
| `café`, `港口` | `naïve`: "a kind of café" | `c3cf137da81cae0c` |
| `direction`, `level_2` | `menu_direction`: "a kind of direction", `level_3`: "a kind of level_2"; 7 cut off | `d27591df19446d1b` |

### Reply shapes and their cases

A reply shape is a first-line form, a `next_action` state or a set of keys of a `search_memory` reply that this change, `list-every-unit-filter-match` or `relate-signals-and-widen-search` added or changed. The rows follow the code's branches: `ranked_paging.summary` and `next_state`, `commands._listing_summary` and `_agent_search_reply`, `read_next_action.state` for a search, the widen notes of `op_find`, `commands._add_near_categories` with `category_counts.near_line`, the category list replies (`_category_list_reply`, `_category_list_pool`, `category_counts.list_line`), and every refusal on the way. Each row names its case in `benchmarks/read_conformance/public_cases.jsonl` (the `search-` prefix is left out here), on the `signals` fixture unless it names `many-categories`, or says "Rust refuses; Python answers" and why. A case may carry `meta`, the request metadata of its call: the owner's read view that it selects is the caller without a complete list that public tools give. A ruled shape needs the counts' clock or a store failure, which no public call controls, or a state that public tools do not reach: faces that are on, an index that is still warming in a vault at rest, or a caller without a list that may send `more`. The Rust search hands that request back to Python instead of answering it, so the shape needs no parity case. A case whose `more` is a literal value carries a value that the decoder accepts and that the request's own digest binds; its other parts (no seen hits, a stale revision or ranking, a position past the end) are invented. Numbers in a form are written N, A to B and T.

| Branch | Form | Case |
|---|---|---|
| Ranked page one, cut | "Found N matches; more may match.", `more_results` | `ranked-first-page` |
| Ranked page one at the pool's depth | "Found 100 matches; more may match, but this search cannot show more of them.", `narrow_search`, no `continuation` | `ranked-first-page-at-pool-depth` |
| Ranked page one, cut, ending otherwise | "; these are the last." or "." after page one | `ranked-page-without-seen-hits-last`, `ranked-page-without-seen-hits-empty`: a value with no seen hits, so the page starts at the first match |
| Ranked page, continued | "Found N more matches, A to B; more may match.", `offset`, `more_results` | `ranked-continued-page` |
| Ranked page, the last | "...; these are the last.", no `next_action`, no `continuation` | `ranked-last-page` |
| Ranked page, at the pool's end | "...; more may match, but this search cannot show more of them.", `narrow_search` | `ranked-pool-end` |
| Ranked page, ranking changed | "The ranking changed since the previous page, so a match may repeat or be missing. " before the line, `list_changed` key | `ranked-changed` |
| Ranked page, continued and empty | "Found no more matches after the first N.", no `next_action` | `ranked-continued-empty` |
| Ranked page, continued and empty, ending otherwise | "Found no more matches after the first N; more may match, but this search cannot show more of them.", `narrow_search`: an empty continued page has no `continuation`, so a page that may hold more ends at the pool's end | `ranked-continued-empty-pool-end`: a value with a stale ranking and a position past it, so `list_changed` and its sentence come first |
| Ranked page one, not cut | "Found N matches.", no paging keys | unchanged; `query` of the `open` fixture |
| List, whole | "Found N matches.", `total` and `total_exact`, no `next_action` | `unit-list-whole-without-near` |
| List, empty | "Found no matches.", `total` 0, `search_miss` | `unit-list-empty` |
| List page one, cut | "Found N of T matches.", `more_results` | `unit-list-first-page` |
| List page one, cut, total not exact | "Found N of up to T matches." | `unit-list-first-page-total-not-exact` |
| List page, continued | "Showing matches A to B of T.", `offset` | `unit-list-continued-page` |
| List page, list changed | "... of up to T. The memory changed since the first page, so a match saved or edited since then may be missing.", `list_changed` key, `more_results` | `unit-list-changed` |
| List page, list changed, the last | the same line, `next_action` state `list_changed`, no `continuation` | `unit-list-changed-last-page` |
| List page, continued and empty | "No matches left after the first N.", no `continuation`; when the memory changed between pages, the memory-changed sentence follows and the state is `list_changed` | `unit-list-continued-empty`: a value with a stale revision whose last unit lies past every match |
| Widened list, whole | "Found N matches: E exact, R related.", `tiers`, `related_reason` on a related hit | `widened-tiers` |
| Widened list page one, cut | "Found N of T matches: E exact, R related." | `widened-first-page-cut` |
| Widened list page, in the related tier | "Showing matches A to B of T: E exact, R related." | `widened-related-page` |
| Widened keyword search | "Found N matches: 0 exact, R related.", from a query in keyword mode | `widened-keyword-query` |
| Widened list, no match | "Found no matches.", `tiers`, `search_miss` | `widened-keyword-no-match` |
| Widen note, ranked by text | "Related categories were not added because a search ranked by its text has no complete list; set mode to keyword to add them." | `widened-ranked-by-text` |
| Widen note, relation check | "... because of the relation check." | `widened-relation-check` |
| Widen note, dimension check | "... because of the dimension check.", `dimension_groups` | `widened-dimension-check` |
| Widen note, person check | "... because of the person check." | Rust refuses; Python answers: a search by person needs faces on. Tried through public tools: `faces.set` with state on changes nothing, because only the owner's terminal command turns faces on, and the widened search with `people` is then refused `FACES_OFF` before any note |
| Widen note, page search | "... because this is a page search." | `widened-page-search` |
| Widen note, connection without ties | "... because this connection cannot use category ties." | `read-view-widened` (`many-categories`, `meta` selects the owner's read view, so the caller has no complete list) |
| Widen note, no complete list | "... because this search has no complete list.", after a ranked `more` or a list that did not run | `widened-no-complete-list`: a ranked value for a widened category search |
| Widen note, ties left out | "N tied categories were left out, because a widened search covers at most 64 categories." | `widened-ties-left-out` (`many-categories`) |
| Near categories, counted | "Categories in use near X: A (N), B (N).", `near_categories`, `search_miss` | `near-categories` |
| Near categories after a hit | the same clause after "Found 1 match.", no `next_action` | `unit-list-whole` |
| Near categories, a tie first | "... To include the tied categories, search again with widen_categories." | `near-categories-tie-first` |
| Near categories, not counted | "... They were not counted in this search.", diagnostic `near_categories_not_counted` | `near-categories-not-counted` |
| Near categories, some counted | "... The ones without a number were not counted in this search." | Rust refuses; Python answers: only the counts' clock stops a count part way |
| Near categories, skipped for time or unavailable | no clause, diagnostic `near_categories_skipped_for_time` or `near_categories_unavailable` | Rust refuses; Python answers: needs the counts' clock or a store that cannot count |
| Category list | "Found N categories in use: A (N), ..., and more.", `categories_in_use`, `categories_beyond_pool`, `categories_not_counted` | `list-categories` |
| Category list, named | "Found N categories in use: A (N), B (N)." | `list-categories-named` |
| Category list, not countable | "The categories in use cannot be counted for this search, ..." | `list-categories-not-countable` |
| Category list, none in use | "No categories are in use in this scope." | `list-categories-none-in-use` |
| Category list, beyond the pool | "... N categories less used in the vault were not counted; name them in categories to count them." | `list-categories-beyond-pool` (`many-categories`) |
| Category list, cut by the clock | "The time ran out before N more were counted.", "The time ran out before any category in use was counted.", diagnostic `categories_in_use_skipped_for_time` | Rust refuses; Python answers: needs the counts' clock |
| Category list, no counts | "The time ran out before the categories in use were counted, so none are listed." or "The categories in use cannot be counted just now.", diagnostic `categories_in_use_` and the cause | Rust refuses; Python answers: needs the counts' clock or a store that cannot count |
| Category list, other callers | "The list of categories in use is not available to this caller." | `read-view-list-categories` (`many-categories`, `meta` selects the owner's read view, so the caller has no complete list) |
| `next_action` on a cut page with a picture | `media_view`, with `continuation` | `cut-page-with-picture` (`many-categories`): evidence saved under a picture's file name, which a note embeds |
| `next_action` while the index warms | `INDEX_WARMING` | Rust refuses; Python answers: the harness runs no case until the vault has come to rest, and a search case starts no indexing |
| Refusal, value not minted | `INVALID_CONTINUATION`, "More is not a value that search_memory returned. ..." | `unit-list-continuation-not-minted`, `ranked-continuation-not-minted` |
| Refusal, value of another search | `INVALID_CONTINUATION`, "This more value continues a different search. ...", also for an exact list's value on a widened search | `continuation-of-another-search` |
| Refusal, value this search cannot continue | `INVALID_CONTINUATION`, "This search cannot continue from this more value. ..." | `continuation-this-search-cannot-continue`, a literal `ul1.` value that carries the list digest of `{"query": "harbor"}` |
| Refusal, value past its size or not canonical | the not-minted refusal | unit tests: `test_search_token_vectors`, `test_search_next_page` |
| Refusal, value for a caller with no list | `INVALID_CONTINUATION`, "continuation is invalid or expired" (older than these changes) | Rust refuses; Python answers: no public call reaches it. Tried under the owner's read view, the only caller without a list that public tools give: `search_memory` refuses `more` under a view first (`read-view-more`, also for a `ul1.` value). The other callers without a list need a connector ceiling, which is host configuration, or projected serving, which stays closed |
| Refusal, widen without categories | `INVALID_ARGUMENT`, "widen_categories needs the categories to widen. ..." | `widen-without-categories` |
| Refusal, widen with the category list | `INVALID_ARGUMENT`, "list_categories counts the categories as named, so it does not widen them. ..." | `widen-with-list-categories` |
| Refusal, widen a passage search | `INVALID_PASSAGE_OPTION`, "Remove widen_categories when result_level is passage. ..." | `widen-passage` |
| Refusal, category list with a query | `INVALID_ARGUMENT`, "list_categories counts exact matches, and a search by query text has no true count. ..." | `list-categories-with-query` |
| Refusal, category list with more | `INVALID_ARGUMENT`, "The list of categories in use has no further page. ..." | `list-categories-with-more` |
| Refusal, category list of an invalid name | `INVALID_FILTER_VALUE`, from the category filter's own check | `list-categories-invalid-category` |
| Refusal, category list of no category name or too many | `INVALID_ARGUMENT`, "None of the named categories is a category name, ..." or "list_categories counts at most N named categories, ..." | `list-categories-no-category-name`, `list-categories-too-many` |
| Refusal, more or deep under a read view | the read view's refusal | `read-view-more`, `read-view-deep` (`many-categories`, `meta` selects the owner's view, which a scope of the fixture serves) |

The forms that these changes leave as they were stay out of the table: "Found no matches so far." during a parser pass, the dimension check's line and its groups, and the notices.

## Risks

- The release gate runs after the cut on a continued page. `annotate_hits` both decides release and cuts to the page, and its notices take result slots; running it over the whole deep ranking would put notices for hits on other pages into this one. So a hit that release withholds shortens its page without a backfill. The cursor counts it, so no later page repeats or shows it. For an owner's unrestricted call only floors (a tombstone, a content floor) and borrowed-page refusals withhold, so the cost is a short page, not a disclosure. Moving the gate before the cut needs `annotate_hits` to release without cutting and to scope its notices to the page.
- A degraded deep run says more may match at its end, also when nothing more matches. It errs toward one more search, not toward a false "these are the last".
