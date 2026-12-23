# Tasks

Merge after 1 January, in the programme's one pull request. Widened search is built whatever test 1 finds; test 1 decides only which ties are accepted (D1). If test 1 is late, the change merges with no accepted tie.

## 1. Tie registries and the proposal flow

- [ ] 1.1 Red first: with an empty `category-ties` overlay, exact search and `schema.inspect` of `categories` are unchanged, and `search_memory` replies without `widen_categories` are byte for byte the base commit's.
- [ ] 1.2 Add the `category-tie-kinds` pack (`kind_of`: `directed`, `transitive`, "a kind of"; `related`: `symmetric`, `one_step`, "related to") and the `category-ties` pack, which holds no tie, under `src/evermatter/vocabulary/packs/core/`, with `page_input=False`. The schema accepts only those two attribute pairs. Check: inspect, save, history and restore work. A tie save leaves every page binding unchanged. A vault tie kind is refused, and a pack test fails if the shipped `category-ties` pack holds an entry.
- [ ] 1.3 Validate ties (D2, D3). Check: an unknown tie kind and `from` equal to `to` are refused naming the field. A duplicate and a mirrored `related` tie are refused naming the existing key. A reversed `kind_of` tie, an unknown endpoint and a duplicate made by an alias are findings.
- [ ] 1.4 Add `review` and the proposal flow (D12). Check: a new tie saved as accepted is refused. A proposed tie's preview and reply carry `would_add` with the exact count and the first 10 units within the caller's view. `schema.inspect` lists proposed ties with their counts. Acceptance by a restricted caller, with an empty reason, or without a prior proposal is refused, each naming the missing step. A deprecated tie stays in history.
- [ ] 1.5 Keep ties out of the category list. Check: a tie naming an unregistered category adds nothing to the category registry or its usage counts. The vocabulary handed to the Rust side is byte for byte unchanged.
- [ ] 1.6 Semgrep C6 and the C4 review. Check: no code compares a tie kind's key, and a test pack that renames `kind_of` behaves the same.

## 2. Widened search

- [ ] 2.1 Red first: with accepted ties `menu_direction` a kind of `direction` and `vision` related to `goal`, widened `direction` returns `direction` lines, then `menu_direction` lines with `related_reason` "a kind of direction". Widened `menu_direction` does not add `direction`. Widened `goal` adds `vision` with "related to goal" and not a kind of `vision`. A proposed tie adds nothing.
- [ ] 2.2 Expand `options.categories` before the plan is built (D4). Check: a cycle ends, a cut at 64 is said, and the plan runs one candidate read.
- [ ] 2.3 Order the whole list by tier, then today's order. Check: with 3 exact and 200 related matches and `limit=2`, pages 1 and 2 hold the exact hits before any related hit.
- [ ] 2.4 Carry the tier in widened keys and `more` values, and `widen_categories` in the digest only when true. Check: `widen_categories: false` gives a reply and continuation byte for byte equal to leaving it out. An exact `more` value is byte for byte the base commit's. A widened value used on an exact search, or the reverse, is refused with `INVALID_CONTINUATION`. A tie accepted between pages yields `list_changed`.
- [ ] 2.5 Add `tiers` and the first line "Found N of T matches: E exact, R related." Check: `tiers.exact + tiers.related == total`.
- [ ] 2.6 Refuse `widen_categories: true` without `options.categories` with `INVALID_ARGUMENT`. Serve a widened request exactly, with one clause, where the complete list does not run. Check: a request with only a `unit.category` filter is refused. A restricted caller, a relation check and a page search get exact hits and the clause.
- [ ] 2.7 Put accepted tie entries first among near categories (D11), once `name-near-categories-and-list-signals` has shipped.
- [ ] 2.8 List `widen_categories` in the `options` description of `search_memory`, and regenerate the tool surface contract, plugins and skill packages.

## 3. Test 1 (read-only, not CI, in the day before the merge)

- [ ] 3.1 Write the test plan: the hard cases, the ten real tasks, the four arms and the pass rules of D1. Name the cost and who pays it before any metered run. Agent runs and marking on the subscription are not metered.
- [ ] 3.2 Take the frozen read-only copy of the vault. An agent marks the right lines of about 20 questions, and the owner checks 10 of them. Keep questions and marks privately, outside the repository.
- [ ] 3.3 Run the four arms with a private harness over the existing tool surface. The ties arm is today's union search over the expansion the harness computes from accepted and proposed ties. Nothing is written to the vault.
- [ ] 3.4 Apply the pass rules with their split denominators. Report misses and extras caused by marks or data, and fix those that the search itself causes before the merge. Accept each tie that adds more right lines than wrong ones, through the owner's save with its result as the reason, and deprecate the rest.
- [ ] 3.5 Record the decision in the pull request, with no vault names or counts.

## 4. Parity and delivery

- [ ] 4.1 Before merge, confirm with the Rust owner that the Rust search hands back every request with `options.categories`. This is unverified here.
- [ ] 4.2 Add a Python-side parity fixture per changed reply and for the registry inventory.
- [ ] 4.3 Add one file under `user-notes/`.
- [ ] 4.4 Run the scoped tests, the OpenSpec strict gate and the public-artifact privacy gate. Record a C4 verdict in the review.
