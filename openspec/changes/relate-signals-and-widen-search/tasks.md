# Tasks

Merge after 1 January, in the programme's one pull request. Every task proves its change with a test in temporary state; task 7 runs against a real vault read-only and is not a CI test.

## 1. Tie registries

- [ ] 1.1 Red first: with an empty `category-ties` overlay, an exact search, a widened search and `schema.inspect` of `categories` give the same hits as without the registries, and `search_memory` replies for requests without `widen_categories` are byte for byte the replies of the base commit.
- [ ] 1.2 Add the `category-tie-kinds` pack with `kind_of` (`directed`, `transitive`, label "a kind of") and `related` (`symmetric`, `one_step`, label "related to"), and the empty `category-ties` pack, under `src/evermatter/vocabulary/packs/core/`; register both specs with `page_input=False`, as `vocabulary_topics.SPEC` is. Check: `schema.inspect`, `schema.save`, `history` and `restore` work for both; a tie save leaves the semantic-language registry hash unchanged and re-parses no page.
- [ ] 1.3 Validate tie shape: a known tie kind, two well-formed and different category keys, immutable `tie_kind`, `from` and `to`. Check: an unknown tie kind and `from` equal to `to` are refused naming the field; an endpoint neither registered nor carried by a current unit, and a cycle of directed ties, are findings that do not refuse the save.
- [ ] 1.4 Keep ties out of the category list. Check: a tie naming an unregistered category adds nothing to the category registry or its usage counts, and the vocabulary handed to the Rust side is byte for byte unchanged by any tie.
- [ ] 1.5 Semgrep C6 and the C4 review: no code compares a tie kind's key; only `direction` and `reach` values branch.

## 2. Widened search

- [ ] 2.1 Red first: a vault with `menu_direction` kind of `direction` and `vision` related to `goal`; widened `direction` returns `direction` lines then `menu_direction` lines with `related_reason` "a kind of direction"; widened `menu_direction` does not add `direction`; widened `goal` adds `vision` with "related to goal" and not a narrower kind of `vision`.
- [ ] 2.2 Expand `options.categories` before the plan is built, through aliases, with the visited set and the 64-category cut, in one search. Check: a cycle of `kind_of` ties terminates; a cut is said in the reply; the plan runs one candidate read.
- [ ] 2.3 Order the whole list by tier, then today's order. Check: with 3 exact and 200 related matches and `limit=2`, pages 1 and 2 hold the exact hits before any related hit; with text, each tier keeps its ranked order.
- [ ] 2.4 Carry the tier in widened order keys and in widened `more` values, and `widen_categories` in the request digest. Check: an exact `more` value is byte for byte the base commit's; a widened value used on an exact search, or the reverse, is refused with `INVALID_CONTINUATION`; a tie saved between pages yields `list_changed`.
- [ ] 2.5 Add `tiers` and the first line "Found N of T matches: E exact, R related." to widened replies. Check: `tiers.exact + tiers.related == total`.
- [ ] 2.6 Refuse `widen_categories` without `options.categories` with `INVALID_ARGUMENT` naming both fixes. Check: a request with only a `unit.category` filter is refused and nothing runs.
- [ ] 2.7 Serve a widened request exactly, with one plain clause in the first line, where the complete list does not run. Check: a restricted caller, a relation check and a page search each get exact hits, no `related_reason`, and the clause.
- [ ] 2.8 List `widen_categories` in the `options` description of `search_memory`; regenerate the tool surface contract, plugins and skill packages.

## 3. Near categories

- [ ] 3.1 Red first: a vault with 12 `aim` statements, 3 `shop_goal` statements and no `goal` statement; an exact `goal` search replies with `near_categories` naming `shop_goal` ("spelled like goal") and its count, and the first line names it; an exact search with three or more matches is byte for byte unchanged.
- [ ] 3.2 Count categories in use with one grouped query over the existing unit rows, every category of each unit, current parents only; cache it with the unit-row freshness. Check: query count per short search is one, and zero on a cache hit; no table is created.
- [ ] 3.3 Add the tie source with the call to widen, the spelling source (ratio floor and shared underscore part) and the meaning source (warm encoder only, 64 uncached words, per-process cache). Check: with embeddings disabled or warming, no model loads and the reply lists tie and spelling entries only; at most five entries, sorted by source, count and key; searched and unused categories never appear.
- [ ] 3.4 Serve near categories only where the complete list runs. Check: a restricted caller's short search has no `near_categories`.

## 4. Category limit

- [ ] 4.1 Red first: a save of a 10-category line commits; a hand-written stored line of 40 categories parses as a unit; a line of 65 stays ordinary Markdown.
- [ ] 4.2 Replace `MAX_CATEGORIES` with the parse ceiling of 64 in `parse_categories`, and rewrite the refusal texts (`parse_categories`, `_CATEGORY_LIST_REMEDIATION`, the compact and rich diagnostics in `semantic_units.py`) so none bakes in a number that the setting decides.
- [ ] 4.3 Add `categories_per_statement` to `memory_settings`: whole numbers 1 to 64, default 32, one owner-scoped file, reset to default. Check: a value of 0, 65 or a word is refused naming the range; show reports the value and whether it is the default.
- [ ] 4.4 Check the limit on statements a save adds or changes. Check: with the limit set to 4, a new 5-category line is refused with `too_many_categories` naming 5, 4 and `memory_settings`; an edit elsewhere on a page that holds an unchanged stored 6-category line commits; changing that line to 7 categories is refused.
- [ ] 4.5 Hand the limit to the Rust side with the vocabulary. Agree the ceiling and the handoff with the Rust owner, and add the parity cases of D11.

## 5. Save tool category list

- [ ] 5.1 Take over `_CATEGORY_HELP` and the `category` descriptions of `AddObservation` and `EditNote` from commit `6168c179b7` on `feat/units-subjects-and-time`, and nothing else from that commit. Check: the description lists every shipped core category from the registry and tells when to list two; the scaffold no-leak test passes.
- [ ] 5.2 Regenerate the tool surface contract and the plugin and skill packages once, together with task 2.8.

## 6. Parity, notes and delivery

- [ ] 6.1 Add a Python-side parity fixture per changed reply (widened reply, short exact reply with near categories, the limit refusal, the registry inventory) for the Rust port to match.
- [ ] 6.2 Add one file under `user-notes/` for the widened search and the near categories.
- [ ] 6.3 Before merge, confirm with the Rust owner that the Rust search hands back every request with `options.categories` and that the parse ceiling moves in the same release. Without that confirmation, ship `near_categories` on widened replies only and leave task 4.2 for the release that moves the Rust ceiling.
- [ ] 6.4 Run the scoped tests, the OpenSpec strict gate and the public-artifact privacy gate; record a C4 verdict in the review.

## 7. Acceptance proof (read-only, not CI)

- [ ] 7.1 Write about 50 questions such as "all goals and vision for project X" and mark their right lines by hand; keep both privately, outside the repository.
- [ ] 7.2 Add a harness that opens the vault read-only, reads candidate ties from a scratch overlay outside the vault, and runs exact, widened and plain search to the end of each list, with no paid model.
- [ ] 7.3 For each candidate tie, count the right and wrong lines it adds over exact search. Keep a tie only if it adds more right lines than wrong ones; if widening as a whole adds more wrong than right, leave the shipped list empty and stop tie work there.
- [ ] 7.4 Report the near categories that hold a right line on short questions, and the stored lines with 9 to 64 categories; re-read the pages of any such line through the per-page reindex.
- [ ] 7.5 Record the decision (which ties ship, if any) in the pull request, with no vault names or counts.
