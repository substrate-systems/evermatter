# Design

## Context

- **Categories.** A unit carries an ordered set of categories, primary first. Each resolves through the category registry: the shipped `categories.yaml` pack plus the vault's `_Schema/semantic-language-registry.yaml`. Well-formed categories that are not registered stay valid. An alias makes two spellings one category for every reader.
- **Exact search over a union.** `options.categories` and a `unit.category` filter match any of a unit's categories exactly, after alias resolution. Several categories in one shortcut already run as one search over their union (`semantic-unit-retrieval`, scenario "Multiple category filter is a union").
- **The complete list.** An owner's exact-plan unit search reads the whole eligible list in its final order, ids and order keys only, before it cuts a page (`unit_listing.py`). The reply carries `total`, and a `more` value when more remain. A `more` value binds a digest of the request and of the ordered key list. Restricted callers, the governed projected path, page searches and searches with relation, person or dimension checks keep their ordinary page.
- **Domain ties.** `vocabulary-topics` is an overlay-only registry with an empty shipped pack and `page_input=False`. A tie in it therefore changes no hash that a page binds, and re-reads no page.
- **Rollback.** The semantic-language registry refuses unknown fields, and its pages bind the core registries' hashes.
- **Rust (unverified here, from the programme's brief).** The Rust search hands every request with a category option back to Python. The Rust save refuses a page with a line that uses a category from the vault's own list. Python hands the Rust side its vocabulary.

## Goals / Non-Goals

**Goals**
- Learn, before any code, whether ties add more right lines than wrong ones.
- If they do: a search can include tied categories on request, in one search, with exact hits first and a reason on every other hit.

**Non-goals**
- The near categories of a short search (`name-near-categories-and-list-signals`) and the category limit (`raise-the-category-limit`). Each is its own change.
- Tie kinds defined by a vault, and tie shapes that no shipped tie kind uses.
- Any change to aliases, exact matching or `kind`.

## Decisions

### D1. The proof comes first and gates the build

The proof runs before any registry, option or reply code exists. It uses only what ships today.

- **Questions.** About 50 questions of the form "all goals and vision for project X". The right lines of each are marked by hand. The questions and marks are kept privately, outside the repository.
- **Runs.** The vault is opened read-only (`vault-read-only-mode`). For each question, three searches run with the same limit, paged to the end through `more`, with no paid model:
  - exact: `options.categories` set to the asked categories;
  - widened: `options.categories` set to the asked categories plus the expansion that the harness computes from the candidate ties by the rules of D4, as one union search;
  - plain: the question as text, with no category option.
  The harness puts each widened hit in the exact or related tier from the categories the hit carries.
- **No new code.** The harness is a private script over the existing tool surface. Candidate ties are data inside the harness. Nothing is written to the vault, and no code path in Evermatter reads a candidate tie.
- **Judging.**
  - Shipped candidates join two shipped core keys only, and they are judged on those keys.
  - Ties for the owner's overlay join that vault's own words, and they are judged on that vault's lines.
  - For each candidate, count the right and wrong lines it adds over exact search across all questions. A candidate passes only if it adds more right lines than wrong ones.
  - If the passing ties together add more wrong lines than right ones, none passes.
- **The gate.** Groups 2 and 3 of `tasks.md` are built only when at least one tie passes.
  - If none passes, the commit that records the decision removes those groups, and the change closes with the proof alone.
  - If only overlay ties pass, the shipped list stays empty and the owner decides whether to save them.
- **Recording.** The decision is recorded in the pull request with no vault names or counts.

Rejected:
- **A scratch tie overlay read by Evermatter.** It would add a seam to production code for a one-off measurement.
- **Building first and measuring after.** The two wide lists tried so far did not pass. Building the registries and tiers before the proof could waste the whole build.

### D2. Ties live in two registries of their own

- `category-tie-kinds`: the shipped pack declares `kind_of` and `related`. A vault does not add tie kinds, so a save of one into the overlay is refused.
- `category-ties`: the shipped pack is empty. A vault declares ties in `_Schema/category-ties.yaml`, one entry per tie, with `attributes: {tie_kind, from, to}`. For `kind_of`, `from` is the narrower category: `menu_direction` is a kind of `direction`.

Both follow `vocabulary-topics`:
- inspect, save, history, restore and a promotion record through `schema.save`;
- `page_input=False`;
- `tie_kind`, `from` and `to` are immutable.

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

A widened search reads the ties from the in-memory registry snapshot. No row, hash or parse state stores them, so a tie save re-reads no page and reaches old notes at once. A tie names categories without registering them. Its words do not enter the vault's category list or its usage counts, and the vocabulary that Python hands the Rust side includes neither tie registry. A page that uses a category named only in a tie saves exactly as it would with no tie.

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

### D8. A widened reply counts each tier

A widened reply adds `tiers: {"exact": n, "related": m}`, and its first line says both counts: "Found 15 of 17 matches: 12 exact, 5 related." The field appears only on widened replies.

### D9. A related hit says why

Each related hit carries `related_reason`: the tie kind's label and the asked category, such as "a kind of direction". The field name avoids `reason`, which hits already use for machine codes.

### D10. Where a widened search cannot run

Where the complete list does not run, the search runs exactly. Its first line says, in one plain clause, that related categories were not added and why. A restricted caller is never served a tie.

### D11. A tie is the first source of near categories

Once ties exist and `name-near-categories-and-list-signals` has shipped, a category that a tie would add comes first among near categories. Its `why` is the tie's reason, and the first line says to search again with `widen_categories`.

### D12. Rust parity and merge

The change merges after 1 January, in the programme's one pull request. Every reply it changes carries `widen_categories: true`, or is a short search with a tie entry. Python serves all of them today (unverified, from the brief). The Rust side later redoes the expansion, tiers, reasons and tie entries, with one parity case per changed reply. The registry inventory that `schema.inspect` serves without a subject gains the two registries. That is the one change to a request that exists today, with its own parity case.

The next page for ordinary search, a text search with no unit filter, is a separate step that changes page 1. Python and Rust change it in the same release. This change does not depend on it.

### Size

The proof takes about one agent day, most of it writing and marking the questions. If the gate passes, groups 2 and 3 take about three agent days. The registries, the expansion, and the tier order with its `more` values carry most of that.

## Risks / Trade-offs

- A widened search reads the whole eligible list of more categories, bounded by 64 categories.
- Fifty questions on one vault may not represent other vaults. That is why shipped ties are judged only on core keys.

## Migration

The packs ship with an empty tie list, and an empty overlay is the same as none. After a rollback, an older release does not read the tie files and every search is exact again.
