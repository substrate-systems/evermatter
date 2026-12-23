# Design

## Context

- **Categories.** A unit carries an ordered set of categories, primary first. Each resolves through the category registry: the shipped `categories.yaml` pack plus the vault's `_Schema/semantic-language-registry.yaml`. Well-formed categories that are not registered stay valid. An alias makes two spellings one category for every reader.
- **Exact search over a union.** `options.categories` and a `unit.category` filter match any of a unit's categories exactly, after alias resolution. Several categories in one shortcut already run as one search over their union (`semantic-unit-retrieval`, scenario "Multiple category filter is a union").
- **The complete list.** An owner's exact-plan unit search reads the whole eligible list in its final order before it cuts a page (`unit_listing.py`). The reply carries `total`, and a `more` value when more remain. Restricted callers, the governed projected path, page searches and searches with relation, person or dimension checks keep their ordinary page.
- **Domain ties.** `vocabulary-topics` is an overlay-only registry with an empty shipped pack and `page_input=False`. A tie in it changes no hash that a page binds, and re-reads no page.
- **Registry entries.** An entry's `status` is `active` or `deprecated`. A deprecated entry stays in history.
- **Rollback.** The semantic-language registry refuses unknown fields.
- **Rust (unverified here, from the programme's brief).** The Rust search hands every request with a category option back to Python. The Rust save refuses a page with a line that uses a category from the vault's own list. Python hands the Rust side its vocabulary.

## Goals / Non-Goals

**Goals**
- A search can include tied categories on request, in one search, with exact hits first and a reason on every other hit.
- A tie counts only after an agent has proposed it with the lines it would add, a review, and test 1. It stays only while it adds more right lines than wrong ones.

**Non-goals**
- Shipped ties. The shipped tie pack is always empty.
- The near categories and the list of categories in use (`name-near-categories-and-list-signals`), the category limit (`raise-the-category-limit`), and the next page of a text search with no unit filter. Each is its own change.
- Tie kinds defined by a vault, and tie shapes that no shipped tie kind uses.
- Any change to aliases, exact matching or `kind`.

## Decisions

### D1. Test 1 decides each tie, never whether widening is built

Widened search is built whatever test 1 finds. Test 1 runs in the day before the merge and decides, for each proposed tie, whether it is accepted. If test 1 is late, the change merges with no accepted tie, and widened search returns exact hits only until a tie is accepted.

- **The frozen copy.** Test 1 runs on a read-only copy of the vault taken once (`vault-read-only-mode`), so the marks stay valid for every arm and every rerun.
- **Questions.** The set holds hard cases and ten real tasks of the owner's work.
  - Hard cases include: a line filed under a word other than the asked one; a line with several categories; a question with more than 100 matching lines; a question scoped to one project.
  - An agent marks the right lines of about 20 questions, and the owner checks 10 of them. Where the owner's mark differs, the owner's mark wins.
  - Questions and marks are kept privately, outside the repository.
- **Arms.** Each question runs in four arms, with no other help:
  - exact search: `options.categories` with the asked categories, one page;
  - the complete list: the same search paged to the end;
  - the complete list plus ties: today's union search over the asked categories plus the expansion that the harness computes from the accepted and proposed ties by D4. The harness puts each hit in a tier from the categories the hit carries;
  - file search: an agent searches the copy's files, with five searches allowed.
- **Pass rules.**
  - **Recall.** The complete list with the accepted ties finds at least 90% of the right lines. For the complete list without ties, right lines filed only under another word are left out of the denominator, because that arm misses them by design.
  - **Precision.** At least 80% of the lines returned are right, split the same way: the arm with ties is judged on all its lines, and the arm without ties only on lines that carry an asked category.
  - **Exact search.** It misses no line that carries the asked category and returns no line that does not.
  - **Totals.** Every `total` equals the true count.
  - **Against file search.** The complete list with the accepted ties finds at least 15 percentage points more of the right lines than file search.
  - **Ties.** A tie is accepted only if it adds more right lines than wrong ones over the complete list without it. If the ties that pass together add more wrong lines than right ones, none is accepted.
  - **Marks and data.** A miss or extra caused by a mark or by the data is recorded and reported, not counted as a defect. An example is a line filed under the asked category but marked wrong.
  - **Defects.** A miss or extra of exact search or the complete list that the search itself causes is a defect, fixed before the merge. With no accepted tie, the recall and file-search rules apply to the arm without ties under its own denominator, so they cannot fail by construction.
- **No new code for the test.** The harness is a private script over the existing tool surface. It reads proposed ties through `schema.inspect` and writes nothing to the vault.
- **Models and cost.** The file-search arm and the real tasks use a model, and so does the marking. Before any metered run, the test plan names its cost and who pays it.
  - Agent runs and agent marking on the subscription are not metered.
  - Metered would be: a run through a paid API, such as repeating the arms on another provider's model or a paid judge.
  - Embeddings are local.
- **Recording.** Each tie's result is recorded in its acceptance reason (D12). The pull request records the decision with no vault names or counts.

Rejected:
- **Gating the whole build on test 1.** A useful widened search needs only one good tie later, and the owner's ties will change after the merge.
- **A scratch tie overlay read by Evermatter.** It would add a seam to production code for a measurement.

### D2. Ties live in two registries of their own

- `category-tie-kinds`: the shipped pack declares `kind_of` and `related`. A vault does not add tie kinds, so a save of one into the overlay is refused.
- `category-ties`: the shipped pack is empty and always stays empty; Evermatter ships no tie. Ties come only from the vault overlay `_Schema/category-ties.yaml`, one entry per tie, with `attributes: {tie_kind, from, to, review}`. For `kind_of`, `from` is the narrower category: `menu_direction` is a kind of `direction`.

Both follow `vocabulary-topics`:
- inspect, save, history, restore and a promotion record through `schema.save`;
- `page_input=False`;
- `tie_kind`, `from` and `to` are immutable; `review` (`proposed` or `accepted`) changes only as D12 says.

A tie save checks the tie's shape: a known tie kind, and two well-formed, different category keys. A tie endpoint that neither the category registry nor any current unit holds is a finding, never a refusal. A cycle of `kind_of` ties is a finding.

Rejected:
- **Ties in the semantic-language registry.** Its loader refuses unknown fields, so an older release would reject the file after a rollback.
- **Aliases.** They destroy exact search.
- **Ties inside `vocabulary-topics`.** That would give `topics` a second meaning that its readers would have to tell apart by key.

### D3. A tie's key, duplicates and mirrored ties

- **The key.** A tie's entry key is the owner's choice in registry token form, as a domain tie's is. It names the entry in history and findings, and carries no meaning.
- **Identity.** A tie's identity is its tie kind and its two categories after alias resolution. For a `symmetric` tie kind the two categories are unordered.
- **Duplicates.** A save of a tie whose identity another tie already has is refused, naming the existing key. So `goal` related to `vision` is refused when `vision` related to `goal` exists.
- **A reversed directed tie.** `b` a kind of `a` beside `a` a kind of `b` is not a duplicate. It is a cycle, a finding.
- **Duplicates made by aliases.** When a later alias makes two ties one, that is a finding. The expansion uses the tie once.

### D4. Tie kinds and what a widened search adds

Each tie kind declares `direction` (`directed` or `symmetric`), `reach` (`transitive` or `one_step`) and a `label`. The registry schema accepts only the two pairs that code implements:
- `directed` with `transitive` (`kind_of`, label "a kind of");
- `symmetric` with `one_step` (`related`, label "related to").

Code branches on those attribute values and never on a tie kind's key (C4). The reason text is the label plus the asked category, so no reason text sits in code (C6).

For each asked category `S`, after alias resolution:
- a `directed` and `transitive` tie adds every category that reaches `S` by following such ties from narrower to broader, to any depth. A visited set ends a cycle. Asking for `direction` adds `menu_direction`; asking for `menu_direction` does not add `direction`.
- a `symmetric` and `one_step` tie adds each category that one such tie joins to `S`.

A category added through a tie never brings further categories through a tie of another tie kind. Tie endpoints resolve through aliases at read time. The expanded set (asked categories first, then added ones by depth and key) is cut at 64, the bound of a shortcut list, and a cut is said. Each added category keeps the first tie that reached it, for its reason.

### D5. Ties are read at search time and register no category

A widened search reads the active ties whose `review` is `accepted` from the in-memory registry snapshot. A proposed tie is never followed. No row, hash or parse state stores them, so a tie save re-reads no page and reaches old notes at once. A tie names categories without registering them. Its words do not enter the vault's category list or its usage counts, and the vocabulary that Python hands the Rust side includes neither tie registry. A page that uses a category named only in a tie saves exactly as it would with no tie.

### D6. `widen_categories` is opt-in and needs `options.categories`

- `search_memory` gains `widen_categories` in `options`, named after `widen_outside_kb`.
- With `true`, the categories shortcut is expanded (D4) before the plan is built, so the search stays one search over the union.
- Leaving the option out, or sending `false`, is an exact search with the same reply and the same request digest. The option enters the digest only when it is true.
- `widen_categories: true` without `options.categories` is refused with `INVALID_ARGUMENT`, naming the fix.
- A `unit.category` clause in `filters` is never expanded, because a Boolean expression with `$ne` or `$contains` has no single widened meaning.

The refusal keeps every widened request inside the set that the Rust search hands back (unverified). It costs the caller one retry when categories sat in `filters`.

### D7. Order, tiers and the complete list

- **Tiers.** A unit is in the exact tier when any of its categories is an asked category, and in the related tier otherwise.
- **Order.** The exact tier comes first, then the related tier, each in today's order for the request. A related hit can never take a page slot while an exact hit remains.
- **The complete list.** A widened search keeps it: `total` counts both tiers, pages continue past 100, and a changed list is said as today.
- **Keys and `more` values.** Widened order keys carry the tier in front. A widened `more` value carries the tier of the last unit shown. An exact `more` value keeps today's bytes.
- **The expansion digest.** The listing revision mixes in `Expansion.digest()`, so a tie saved between pages changes the list. It is the first 16 hex characters of the SHA-256 of `json.dumps([asked, added, sorted(reasons.items())], ensure_ascii=False)` with Python's default separators, `", "` and `": "`. The Rust side must reproduce those exact bytes, or its `more` values will not continue Python's.
- **The 64 bound.** Every asked category is kept, however many are asked; tied categories are added only while the set holds fewer than 64, so only added ones are cut.

### D8. A widened reply counts each tier

A widened reply adds `tiers: {"exact": n, "related": m}`, and its first line says both counts: "Found 15 of 17 matches: 12 exact, 5 related." The field appears only on widened replies.

### D9. A related hit says why

Each related hit carries `related_reason`: the tie kind's label and the asked category, such as "a kind of direction". The field name avoids `reason`, which hits already use for machine codes.

### D10. Where a widened search cannot run

Where the complete list does not run, the search runs exactly. Its first line says, in one plain clause, that related categories were not added and why. A restricted caller is never served a tie.

The search decides this from its arguments before it runs: a query in any mode but keyword, the next page of such a ranked search, a page search, or a relation, person or dimension check. The exact search then runs once, and its timings and explanation describe it alone. Should the complete list still not run for some other reason, the search runs again exactly, and the reply carries the timings and explanation of that second run only.

### D11. A tie is the first source of near categories

Once `name-near-categories-and-list-signals` has shipped, a category that an accepted tie would add comes first among near categories. Its `why` is the tie's reason, and the first line says to search again with `widen_categories`.

### D12. An agent proposes a tie; review and test 1 accept it

1. **Propose.** An agent saves a tie with `review: proposed` through `schema.save`.
   - The preview and the committed reply carry `would_add`: how many units, within the caller's view, the tie would add to an exact search, and the first 10 of them in list order, each with its page, unit and text.
   - For `kind_of`, these are the units in `from` (and its accepted narrower kinds) that do not carry `to`. For `related`, they are the units of either end that do not carry the other, for each direction.
   - The count comes from the complete-list reader, so it is exact.
   - A save with `review: accepted` is refused when no proposed entry with the same identity exists, so every tie starts proposed.
2. **Inspect.** `schema.inspect` of `category-ties` lists proposed ties with their `would_add` count, so a reviewer sees what each would bring.
3. **Accept.** A proposed tie becomes `accepted` through a save that carries a `reason` stating the tie's test-1 result: right and wrong lines added. The promotion record keeps the reason. The code checks exactly three things:
   - the tie was saved as proposed first;
   - the caller is on an owner connection, with owner write authority;
   - the reason is not empty.

   That stops restricted callers, and acceptance without a recorded proposal and reason. It does not stop an agent on the owner's connection, which holds owner write authority, from proposing and accepting a tie in two calls. The review and test 1 are a process rule, made visible by the recorded proposal and reason, and not enforced by code.

   Cost when the check fires wrongly: an owner-connection caller that sends an empty reason, or accepts before proposing, gets a refusal naming the missing step and retries once. The caller pays.

   Open item: an operator-only door, a way to accept that only the owner in person can use, does not exist. Until it does, the record is the only guard against an agent accepting its own proposal.
4. **Retire.** A tie that fails test 1, or a later rerun, is deprecated with its reason. It is never deleted, so history shows why it went.

Only accepted, active ties are followed by a widened search or offered as near categories. A proposed tie changes no reply except its own save and `schema.inspect`.

A tie written by hand into the overlay file with `review: accepted` takes effect at the next search, with no proposal on record. Only the owner can write that file, so this is the owner's own door, and the review rules above bind the save tool alone.

A caller that the save tool refuses gets `audience_restricted` with a `remediation` that names the step: only the owner's own connection proposes or accepts a tie. A save whose `would_add` count cannot run after the commit returns the committed save with that count marked unavailable, never an error.

Rejected:
- **Accepting on save.** A wide tie can add more wrong lines than right ones, and an untested tie would widen every search that asks.
- **A status value `proposed`.** Entry `status` is shared by every registry, and readers treat every non-deprecated entry as live. A closed attribute of this registry keeps the meaning local (C4).

### D13. Rust parity and merge

The change merges after 1 January, in the programme's one pull request. Every reply it changes carries `widen_categories: true`, a tie save or inspect, or a short search with a tie entry. Python serves all of them today (unverified, from the brief). The Rust side later redoes the expansion, tiers, reasons and tie entries, with one parity case per changed reply. The registry inventory that `schema.inspect` serves without a subject gains the two registries. That is the one change to a request that exists today, with its own parity case.

### Size

- Registries, the proposal flow and the expansion: about two agent days.
- Tier order, `more` values and replies: about one and a half agent days.
- Test 1, in the day before the merge: about one agent day, most of it running the arms and marking. The owner's ten checks are not counted.

## Risks / Trade-offs

- A widened search reads the whole eligible list of more categories, bounded by 64 categories. Every widened page reads that whole union and loses the keyset seek, the bounded read that starts after the cursor, because the tier is computed from each unit's categories and is not an index key. This is acceptable because widening is opt-in and asks for a few categories at a time, and a page still serves at most 100 hits. If union lists grow large, a tier column in the index would restore the seek.
- Ties help a few vocabularies where one label is truly a kind of another. They do not replace meaning-based search, which remains how an agent finds lines filed under labels that no tie joins.
- Test 1 on one vault judges that vault's ties only. That is all it needs to judge, because ties come only from that vault's overlay.
- `would_add` reads a complete list on each tie preview. Previews are rare and owner-driven.

## Migration

The packs ship with an empty tie list, and an empty overlay is the same as none. After a rollback, an older release does not read the tie files and every search is exact again.
