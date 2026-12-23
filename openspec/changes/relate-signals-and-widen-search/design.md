# Design

## Context

- **Categories.** A unit carries an ordered set of categories, primary first (`semantic-unit-language`, "A Unit's Categories Are An Ordered Set"). Each resolves through the category registry: the shipped `categories.yaml` pack plus the vault's `_Schema/semantic-language-registry.yaml`. Unregistered well-formed categories stay valid. An alias makes two spellings one category for every reader.
- **Exact search.** `options.categories` (the `categories` shortcut) and a `unit.category` filter match any of a unit's categories exactly, after alias resolution, before ranking. Several categories in one shortcut are already one search over their union (`semantic-unit-retrieval`, "Exact Category And Kind Filtering").
- **The complete list.** An owner's `search_memory` search whose results are units through an exact plan reads the whole eligible list in its final order, ids and order keys only, before it cuts a page (`unit_listing.py`). The reply carries `total`, and `continuation` when more remain. A `more` value binds a digest of the request and of the ordered key list. A key is `(updated, parent_path, source_order, unit_ref)`. Restricted callers, the governed projected path, page searches and searches with relation, person or dimension checks keep their ordinary page.
- **Domain ties.** `vocabulary-topics` (`vocabulary_topics.py`) is an overlay-only registry with an empty shipped pack. Its spec sets `page_input=False`: no page's rows read it, so a tie changes no hash that a page binds and re-reads no page. A tie names a registry and a key; a tie to a key that no longer exists is ignored with a finding.
- **Rollback.** The semantic-language registry refuses unknown fields (`semantic_language_registry.py`: unknown root fields and unknown definition fields are findings that make the file invalid). A tie written into that file would make an older release reject the whole file after a rollback. Its content hash is also bound by every page, so any change to it re-parses every page.
- **The category limit.** `MAX_CATEGORIES = 8` (`semantic_units.py`) bounds `parse_categories`. A compact line over it stays ordinary Markdown and, under validation, carries a `too_many_categories` error that refuses the save; a rich block falls back to its title category with the same error. The remediation text bakes in the number.
- **Rust.** The Rust search hands every request with a category option back to Python, and the Rust save refuses a page with a line that uses a category from the vault's own list. Python hands the Rust side its vocabulary. The Rust parser enforces the same limit of 8. (These facts come from the programme's brief; the Rust source is outside this repository.)

## Goals / Non-Goals

**Goals**
- A search can include related categories on request, in one search, with exact hits first and a reason on every other hit.
- A short category search tells the agent which nearby words the vault uses.
- The category limit is a guard, not a vocabulary rule; the owner sets it for the store, and every page derives under the same value.
- Nothing stored changes except the derived unit rows, which derive again through the existing path when the category limit changes (D11). Every request that exists today keeps its reply, except the two named in D10 and D12.

**Non-goals**
- No ties ship until the proof in D13 says so.
- No change to aliases, exact matching or the meaning of a category.
- No change to `kind`.
- The change mark on a changed basis and "rests on" links (points 5 and 6 of the approved design) belong to another owner.

## Decisions

### D1. Ties live in two registries of their own

Two new registries on the shared contract:

- `category-tie-kinds`: the shipped pack declares `kind_of` and `related`. A vault may add a tie kind from the same closed attribute values.
- `category-ties`: the shipped pack is empty. A vault declares ties in `_Schema/category-ties.yaml`, one entry per tie, with `attributes: {tie_kind: <tie kind key>, from: <category key>, to: <category key>}`. For a directed tie kind, `from` is the narrower category: `menu_direction` is a kind of `direction`.

Both follow `vocabulary-topics`: inspect, save, history, restore and a promotion record through `schema.save`; `page_input=False`; usage that strands nothing; `tie_kind`, `from` and `to` immutable, so a changed tie is another tie. A tie save validates shape (known tie kind, two well-formed and different category keys). A tie endpoint that the category registry does not hold and no current unit carries is a finding, never a refusal. A cycle of directed ties is a finding; the expansion is safe against it (D3).

Rejected:
- **Ties in the semantic-language registry.** Its loader refuses unknown fields, so an older release would reject the whole file after a rollback, and its content hash is bound by every page, so each tie save would re-parse every page.
- **Aliases.** An alias makes two words one category for every reader and destroys the exact search.
- **Relations between pages or units.** Categories are vocabulary, not content; a relation would need stored edges and a graph walk per search.
- **Ties inside `vocabulary-topics`.** That registry ties an entry to a domain; reusing it for category-to-category ties would overload `topics` with a second meaning that its readers would have to tell apart by key.
- **One registry holding both tie kinds and ties.** Readers would tell the two entry shapes apart by a role, and the shipped "empty list" would no longer be empty. Two small registries are simpler to validate and to inspect.

### D2. Tie kinds are entries with closed attributes

Each tie kind declares:

- `direction`: `directed` or `symmetric`, the values the relation registry already uses;
- `reach`: `transitive` or `one_step`;
- `label`: the words that open a related hit's reason, such as "a kind of" or "related to".

Shipped: `kind_of` is `directed`, `transitive`, label "a kind of"; `related` is `symmetric`, `one_step`, label "related to".
Code implements the four closed values and never branches on a tie kind's key (C4). The reason is the label followed by the asked category, so no reason text sits in code (C6).

Rejected:
- **Two hard-coded tie kinds.** Code would branch on the keys `kind_of` and `related`, which C4 forbids.
- **`reach` alone.** Whether a tie reads both ways would then follow from the key.
- **`depth: <n>`.** Only "to the end" and "one step" are approved; an open number invites tuning that the proof has not justified.

### D3. What a widened search adds

For each asked category `S`, after alias resolution:

- a `directed` and `transitive` tie adds every category that reaches `S` by following such ties from narrower to broader, to any depth. Asking for `direction` adds `menu_direction`; asking for `menu_direction` does not add `direction`, because not every direction is a menu direction. The walk keeps a visited set, so a cycle ends it.
- a `symmetric` and `one_step` tie adds each category that one such tie joins to `S`, from either end.
- A `directed` and `one_step` tie adds the narrower end only; a `symmetric` and `transitive` tie adds its connected component. Both combinations are defined so a vault tie kind can use them; neither ships.

The sources do not compound: a category reached through `related` does not bring its own narrower kinds. Tie endpoints resolve through the category registry's aliases at read time. The expanded set, asked categories first, then added ones by depth and key, is cut at 64 categories, the bound of a shortcut list (`structured_filters.MAX_LIST_VALUES`); a cut is said in the reply.
Each added category keeps the first tie that reached it, for its reason.

Rejected:
- **Widening upward.** Broader categories add lines that do not answer the question.
- **Compounding related and kind-of steps.** Each step drifts further from the question, and the proof has no basis to accept the drift.

### D4. Ties are read at search time and register no category

A widened search reads the ties from the in-memory registry snapshot. No row, hash or parse state stores them, so a tie save re-reads no page and reaches old notes at once.
A tie names categories without registering them. It is not part of the vault's category list, it changes no category usage count, and the vocabulary that Python hands the Rust side does not include either tie registry. A page that uses a category named only in a tie saves through the Rust save exactly as it would with no tie.

Rejected:
- **Requiring tie endpoints to be registered categories,** as a domain tie requires its key. That would push owners to register their words in the vault's category list, which the Rust save then refuses on pages, and open categories are valid unregistered.

### D5. `widen_categories` is opt-in and needs `options.categories`

`search_memory` gains the option `widen_categories: true`, in `options`, beside `categories`. The name follows `widen_outside_kb`.
Without it, a category search is exact, and its reply is unchanged byte for byte.
With it, the categories shortcut is expanded (D3) before the plan is built, so the search stays one search over the union.
`widen_categories` without `options.categories` is refused with `INVALID_ARGUMENT`, naming the fix: put the categories in `options.categories`, or leave out `widen_categories`. A `unit.category` clause in `filters` is never expanded, because a Boolean expression with `$ne` or `$contains` has no single meaning when widened.
The option's description in the `options` field lists it. That changes the published tool surface once, after 1 January.

The refusal prevents a widened request that would silently run exactly. It costs one retry when it fires on a caller who put categories in `filters`, and that caller pays it. It also keeps every widened request inside the set that the Rust search hands back.

Rejected:
- **Widening by default.** The approved design keeps exact as the default; a default change would change every category reply.
- **Running two searches, exact then related, and joining them.** Two candidate reads, two cut points and no single order for paging.
- **Widening `unit.category` filters.** See above.

### D6. Order, tiers and the complete list

Every eligible unit of a widened search falls in one tier: **exact** when any of its categories is an asked category, else **related**. The final order is the exact tier first, then the related tier, each in today's order for the request (recency for an empty query, the ranked order with text). A related hit can never take a page slot while an exact hit remains, because the tiers are ordered over the whole list before a page is cut.

A widened search runs where the complete list runs and keeps it: `total` counts both tiers, pages continue past 100 through `more`, and a changed list is said as today.
Its order keys gain the tier in front, so the list fingerprint changes when a unit moves between tiers. A widened `more` value carries the tier of the last unit shown as one added payload field; an exact `more` value keeps today's bytes. The request digest includes `widen_categories`, so a widened value never continues an exact search or the reverse. It does not include the ties: a tie saved between pages changes the list, which the fingerprint already reports.

Rejected:
- **Interleaving tiers by score.** Related hits could push exact hits off a page, which the approved design forbids.
- **A new token version for every search.** It would change the bytes of exact replies.

### D7. A widened reply counts each tier

A widened reply adds `tiers: {"exact": n, "related": m}`, beside `total`, and its first line says both: "Found 15 of 17 matches: 12 exact, 5 related."
The agent then tells the owner how many lines are goals and how many were added, without counting reasons across pages it has not read, and can decide to stop after the exact tier. Counting costs nothing extra, because the tier is known while the list is ordered. The field appears only on widened replies, so no existing reply changes.

Rejected:
- **`total` alone.** The agent cannot say how many lines answer the question exactly until it has paged through every hit.

### D8. A related hit says why

Each related hit carries `related_reason`: the tie kind's label and the asked category, such as "a kind of direction" or "related to goal". An exact hit carries no reason. The field name avoids `reason`, which hits already use for machine codes.

### D9. Where a widened search cannot run

Where the complete list does not run (a restricted caller, the governed projected path, a page search, a relation, person or dimension check on the hits, or a grouping), the search runs exactly, and its first line says that related categories were not added and why, in one plain clause. A restricted caller is never served a tie.
This degrades without a new refusal: the agent gets the exact answer in one call and knows what it lacks.

Rejected:
- **Refusing.** The request is valid; a refusal would cost a retry and still not widen.
- **Widening without the complete list.** These paths cut a bounded candidate window before ranking, where related hits could push exact hits out.

### D10. Near categories on a short category search

When a category search through `options.categories` finds fewer than three matches in its whole list, the reply adds `near_categories`: up to five entries `{"category", "count", "why"}`, and its first line names them, such as "Categories near goal in this vault: aim (12), shop_goal (3)." When an entry comes from a tie, the line also says to search again with `widen_categories`.

- **Few.** Fewer than three matches in the complete list (`total` below 3), widened or not. Zero is the main case; one or two catch a word the owner rarely used. A fixed small number keeps the field off ordinary searches. The threshold is a named constant, not vocabulary.
- **Which categories.** Only categories that current statements carry: one grouped count over the existing unit rows (primary and further categories, each resolved, current parents only), cached until the unit rows change. No stored row is added. A category already searched is never suggested, and neither is one with no current statement.
- **Near, in this order:**
  1. a tie (D3) that would add it: "a kind of goal", "related to goal";
  2. spelling: a normalized similarity ratio at or above a fixed floor, or a whole underscore-separated part shared with the asked key (`goal` and `shop_goal`): "spelled like goal";
  3. meaning: only when the embedding encoder is already warm in the serving process, the cosine similarity of the two words at or above a fixed floor: "close in meaning to goal". The search never loads or waits for a model, embeds at most 64 uncached words per request, and caches vectors per process by model and word. No paid model is called.
  A category reached by several sources keeps the first. Entries sort by source, then count descending, then key.
- **Who.** Only where the complete list runs (D9), so counts never reach a restricted caller.

**The frozen-reply check.** Adding `near_categories` to a short exact reply changes the bytes of a request that exists today. Putting it behind `widen_categories` would defeat its purpose: the agent that guessed the wrong word does not know to widen. This change therefore adds it to short exact replies as a field that appears only when the result is short, and accepts the changed bytes because the change merges after 1 January, every such request carries `options.categories` and so is served by Python today, and the Rust port gets a parity case for it when it ports category search. Before merge, the Rust owner confirms that the Rust search still hands back every request with `options.categories`; without that confirmation the field ships on widened replies only (task 6.3).

Rejected:
- **A threshold relative to `limit`.** A search with `limit=5` and four matches has found everything; suggesting words there is noise.
- **Suggestions on every search.** Every exact reply would change.
- **Suggestions from the category registry instead of unit rows.** A registered word that no statement carries is no help, and an unregistered word in use would be missed.
- **A paid or newly loaded model for meaning.** Not justified for a hint; spelling and ties work without it.

### D11. The category limit: one store value that the page binding carries

A line's categories decide whether it is a unit at all: a line with 9 categories saved under a limit of 8 is stored as no unit. So the limit is part of the grammar. A store whose pages were derived under one limit and read under another would answer differently for a page saved before a change than for one saved after it. Changing the limit is therefore a parser change for the whole store, and every page derives again.

- **One value.** `semantic_units.MAX_CATEGORIES` becomes the store's effective limit, read from one place. The parser and the save use the same value, as they use 8 today: a line over it stays ordinary Markdown when read, and a save that writes one is refused with `too_many_categories`, naming the statement's count and the limit. There is no separate parse ceiling and save limit, because two values would let a stored line be a unit on one read path and not on another.
- **Where it lives: the store, not the owner.** The value lives in a small vault file of its own, `_Schema/unit-limits.yaml` (`schema_version: 1`, `max_categories: <n>`), not in a per-owner `memory_settings` file. It changes derived rows for every reader of the store, it must travel with the vault to every machine, backup and export that derives its pages, and it must be one value for every principal, so a per-owner or machine-local file is the wrong home. Without the file the value is the shipped default, 32, high enough that normal use never meets it. Allowed values are whole numbers from 1 to 64.
- **How it is set.** `memory_settings` shows the value and changes it as `categories_per_statement`, because that is where an owner looks for a setting. Only a caller with owner write authority may change it. The change is written to the vault file with a reason, a snapshot of the replaced bytes and a `log.md` entry, as a registry save is, and the reply says that every page derives again. `reset` removes the file.
- **What makes the store derive again: the page binding.** Every page binds the semantic-language binding, today `"<schema_version>:<content_hash>"`, and a page whose bound value differs from the current one is parsed again (`semantic_contract.py`). The binding gains a suffix carrying the limit whenever the limit is not 8: `"<schema_version>:<content_hash>:c<n>"`. A limit of 8 keeps today's bytes, so an older store derived under 8 is current under 8. Any other limit changes every page's binding once, and the existing re-derive path parses each page again, as a category save does today. Every site that builds the binding string calls one function that adds the suffix. The file's own content hash, which save guards compare, does not change.
- **Upgrade.** The shipped default moves from 8 to 32, so the first start of this release re-derives every page of every store once, through the same path. That is the cost of making the default high; keeping 8 as the default would avoid it and keep the arbitrary limit the owner asked to remove.
- **Lowering never drops a stored unit.** A change to a lower value is refused while any current statement carries more categories than the new value; the refusal names how many statements on how many pages do, read from the existing unit rows. Raising is always allowed, and after it a stored line of 9 categories becomes a unit when its page derives again.
- **Rust.** The read engine's unit state (`read_engine_unit_state.state`, on the Rust owner's branch) already hands `max_categories` from `semantic_units.MAX_CATEGORIES` to Rust beside the vocabulary. That stays the only source Rust reads: it carries the store's effective value, the setting included. A Rust save checks that its frame states the same value as the store and refuses otherwise. Rust builds the same binding suffix. A parity case covers a 9-category line under 8 (no unit), the same line after a raise to 32 (a unit, in both engines, with the same binding), and a save over the limit. This part merges after 1 January in the release where Rust moves too.

Rejected:
- **Save-only limit with a fixed parse ceiling.** Pages saved before and after a change would hold different rows for the same text until each page happened to be parsed again.
- **Folding the value into the vocabulary digest.** Pages do not bind it, so no page would derive again.
- **A field in `_Schema/semantic-language-registry.yaml`.** It would change the bound hash, but the file refuses unknown fields, so an older release would reject the whole file after a rollback.
- **A parser or structural format number.** `STRUCTURAL_FORMAT` describes retained parser facts independent of vocabulary; bumping it is a new parser version, which the constraints forbid, and it would fire once rather than on every change of the value.
- **A per-owner `memory_settings` file.** The value is a property of the store's derived rows, not of one owner's preferences.

### D12. The save tools list the categories

`add_observation` and `edit_note` describe `category` with the text written on `feat/units-subjects-and-time` (commit `6168c179b7`, `_CATEGORY_HELP` in `public_tools.py`): one statement can need several keys; check each clause; a statement that both states something and sets a limit lists the two keys, primary first; one key per role; then the shipped core categories from the registry, and `schema.inspect` for the vault's own. Only that text moves; the rest of that commit stays with its branch.
The descriptions change the published tool surface and its digest once, after 1 January, with the option description of D5. The two new registries also appear in the registry inventory that `schema.inspect` serves without a subject; bootstrap does not list them. These are the second exception to unchanged replies; each gets a parity case if the Rust port serves it.

### D13. The proof that decides whether any tie ships

An acceptance run, not a CI test:

- About 50 questions of the form "all goals and vision for project X", each with its right lines marked by hand.
- The vault is opened read-only (`vault-read-only-mode`). Candidate ties are given to the harness in a scratch overlay outside the vault; nothing is written to the vault.
- For each question, exact, widened and plain search (the question as text, no category filter) run with the same limit and paging to the end. No paid model is used.
- For each candidate tie, count the right and wrong lines it adds over exact search across all questions. A tie stays only if it adds more right lines than wrong ones. If widening as a whole adds more wrong lines than right, the shipped list stays empty and tie work stops there.
- The run also reports, for questions with fewer than three exact matches, how many near categories hold a right line.
- Results are recorded privately with the questions; the repository holds only the harness and the decision.

### D14. Rust parity and merge

The change merges after 1 January, in the programme's one pull request. Until the Rust port takes over category search, Python serves every reply this change alters. The Rust side later redoes the tier order, the reasons, the tier counts and the near categories, with one parity case per changed reply, and moves its category limit and binding suffix in the same release as Python (D11).

The next page for ordinary search (a text search with no unit filter) is a separate step of the programme. It changes page 1, its token and its first line, so Python and Rust change it in the same release. This change does not depend on it: widening and near categories ride only on the complete list of a unit filter search.

## Risks / Trade-offs

- A widened search reads the whole eligible list of more categories. Its cost is the complete list's cost over a larger set, bounded by 64 categories.
- The grouped count runs on short category searches only and is cached; a large vault with many categories pays it once per change of unit rows.
- Meaning closeness depends on whether a model is warm, so the same short search can suggest more words on a warm process. The `why` names the source, so the agent sees why.
- Every change of the category limit, and the first start of this release, re-derives every page of the store once.

## Migration

No stored data is rewritten by hand. The two packs ship, and an empty tie overlay is the same as none. The first start of this release derives every page again under the limit of 32 (D11). After a rollback, an older release does not read `_Schema/category-ties.yaml`, `_Schema/category-tie-kinds.yaml` or `_Schema/unit-limits.yaml`: every search is exact again, and pages whose binding carries a limit suffix derive again under 8, because their bound value no longer matches.
