# Tasks

Merge after 1 January, in the programme's one pull request. Group 1 runs first, read-only, and is not a CI test. **Gate: groups 2 and 3 are built only if group 1 passes (task 1.4).**

## 1. Proof (read-only, not CI)

- [ ] 1.1 Write about 50 questions such as "all goals and vision for project X" and mark their right lines by hand. Keep both privately, outside the repository.
- [ ] 1.2 Write a private harness over the existing tool surface. It opens the vault read-only and, for each question, runs exact, widened and plain search to the end of each list with no paid model. The widened run is today's union search over the asked categories plus the expansion that the harness computes from candidate ties by D4. The harness puts each hit in a tier from the categories the hit carries. Nothing is written to the vault, and no Evermatter code reads a candidate tie.
- [ ] 1.3 Judge each candidate tie by the right and wrong lines it adds over exact search. Shipped candidates join core keys only. Overlay candidates join that vault's words and are judged on that vault's lines.
- [ ] 1.4 **Gate.** A tie passes only if it adds more right lines than wrong ones, and none passes if the passing ties together add more wrong than right. If none passes, remove groups 2 and 3 from this file in the commit that records the decision, and close the change with the proof. If only overlay ties pass, the shipped list stays empty.
- [ ] 1.5 Record the decision in the pull request, with no vault names or counts.

## 2. Tie registries (only after the gate)

- [ ] 2.1 Red first: with an empty `category-ties` overlay, exact search and `schema.inspect` of `categories` are unchanged, and `search_memory` replies without `widen_categories` are byte for byte the base commit's.
- [ ] 2.2 Add the `category-tie-kinds` pack (`kind_of`: `directed`, `transitive`, "a kind of"; `related`: `symmetric`, `one_step`, "related to") and the empty `category-ties` pack under `src/evermatter/vocabulary/packs/core/`, with `page_input=False`. The schema accepts only those two attribute pairs. Check: inspect, save, history and restore work. A tie save leaves every page binding unchanged. A vault tie kind is refused.
- [ ] 2.3 Validate ties (D2, D3). Check: an unknown tie kind and `from` equal to `to` are refused naming the field. A duplicate and a mirrored `related` tie are refused naming the existing key. A reversed `kind_of` tie, an unknown endpoint and a duplicate made by an alias are findings.
- [ ] 2.4 Keep ties out of the category list. Check: a tie naming an unregistered category adds nothing to the category registry or its usage counts. The vocabulary handed to the Rust side is byte for byte unchanged.
- [ ] 2.5 Semgrep C6 and the C4 review. Check: no code compares a tie kind's key, and a test pack that renames `kind_of` behaves the same.

## 3. Widened search (only after the gate)

- [ ] 3.1 Red first: with `menu_direction` a kind of `direction` and `vision` related to `goal`, widened `direction` returns `direction` lines, then `menu_direction` lines with `related_reason` "a kind of direction". Widened `menu_direction` does not add `direction`. Widened `goal` adds `vision` with "related to goal" and not a kind of `vision`.
- [ ] 3.2 Expand `options.categories` before the plan is built (D4). Check: a cycle ends, a cut at 64 is said, and the plan runs one candidate read.
- [ ] 3.3 Order the whole list by tier, then today's order. Check: with 3 exact and 200 related matches and `limit=2`, pages 1 and 2 hold the exact hits before any related hit.
- [ ] 3.4 Carry the tier in widened keys and `more` values, and `widen_categories` in the digest only when true. Check: `widen_categories: false` gives a reply and continuation byte for byte equal to leaving it out. An exact `more` value is byte for byte the base commit's. A widened value used on an exact search, or the reverse, is refused with `INVALID_CONTINUATION`. A tie saved between pages yields `list_changed`.
- [ ] 3.5 Add `tiers` and the first line "Found N of T matches: E exact, R related." Check: `tiers.exact + tiers.related == total`.
- [ ] 3.6 Refuse `widen_categories: true` without `options.categories` with `INVALID_ARGUMENT`. Serve a widened request exactly, with one clause, where the complete list does not run. Check: a request with only a `unit.category` filter is refused. A restricted caller, a relation check and a page search get exact hits and the clause.
- [ ] 3.7 Put tie entries first among near categories (D11), once `name-near-categories-and-list-signals` has shipped.
- [ ] 3.8 List `widen_categories` in the `options` description of `search_memory`, and regenerate the tool surface contract, plugins and skill packages.
- [ ] 3.9 Before merge, confirm with the Rust owner that the Rust search hands back every request with `options.categories`. This is unverified here. Add a Python-side parity fixture per changed reply and the registry inventory, and one file under `user-notes/`.
- [ ] 3.10 Run the scoped tests, the OpenSpec strict gate and the public-artifact privacy gate. Record a C4 verdict in the review.
