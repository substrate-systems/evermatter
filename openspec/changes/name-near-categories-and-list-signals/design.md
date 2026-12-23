# Design

## Context

- **Exact search and the complete list.** `options.categories` matches any of a unit's categories exactly, after alias resolution. Where the complete list runs, an owner's exact-plan unit search reads the whole eligible list before it cuts a page, and the reply carries `total` (`unit_listing.py`). Restricted callers, the governed projected path, page searches and searches with relation, person or dimension checks keep their ordinary page.
- **Categories in use.** `vocabulary/usage.py` `categories()` counts units per category from the graph's unit rows: the primary category and each further one, resolved through aliases. It keeps only registered keys (`key in snapshot.entries`), counts the whole vault, and has no cache.
- **The save tool text.** Commit `6168c179b7` on `feat/units-subjects-and-time` adds `_CATEGORY_HELP` in `public_tools.py` and uses it as the `category` description of `AddObservation` and `EditNote`. Task 2.4 of `connect-units-to-subjects-sources-and-time` on that branch asks for a rerun of the two-category capture cases. Those are the cases that task 5.3 of the archived `type-units-with-several-categories` ran: one statement needing two categories and single-category controls.
- **Rust (unverified here, from the programme's brief).** The Rust search hands every request with a category option back to Python.

## Goals / Non-Goals

**Goals**
- An agent whose category word finds little learns which words the vault uses, with counts it can trust for this request.
- The reply is the same in both engines and on warm and cold processes, whenever both finish within the request's time budget; a request that runs out of budget leaves the field out and says so in diagnostics.
- The save tools tell the agent the shipped categories and when to list two.

**Non-goals**
- Widening a search through ties: that is `relate-signals-and-widen-search`.
- Closeness in meaning (D3).

## Decisions

### D1. When near categories appear

A search through `options.categories` adds `near_categories` when the complete list runs and its `total` is below three. Zero is the main case. One or two matches catch a word the owner rarely used. The threshold is a named constant, not vocabulary. A search with three or more matches is unchanged. A restricted caller never gets the field, so counts never reach it.

Rejected:
- **A threshold relative to `limit`.** A search with `limit=5` and four matches has found everything, so suggestions there are noise.
- **Suggestions on every search.** Every exact reply would change.

### D2. Which categories, counted how

1. **Candidates.**
   - `usage.categories()` gains a mode that keeps unregistered keys, because open categories are valid unregistered and the owner's word may be one.
   - The candidates are the categories within close spelling of an asked category, plus the 16 most used in the vault by that read's count, then key.
   - Ties come first if the tie change ships.
   - An asked category is never a candidate. The pool is cut at 64 by source, vault count, then key, the bound of a shortcut list.
2. **Counts.**
   - One union search over the pool runs through the complete-list reader with the request's own filters, scope and caller, reading ids and categories only.
   - It counts each unit once under each pool category it carries.
   - A candidate with a count of zero is dropped. So a project-scoped search names only categories it can return, with counts it can return.
3. **Close spelling.** Two resolved keys are close when they share a whole underscore-separated part of at least three characters (`goal` and `shop_goal`). They are also close when their edit distance, counted in code points, is at most 1 where the shorter key has at most five characters, and at most 2 otherwise. Edit distance and splitting on `_` port byte for byte. A similarity ratio would depend on the library.
4. **Order and reasons.**
   - Sources come in this order: tie (if shipped), spelling, use. A candidate reached by several keeps the first.
   - Entries sort by source, count descending, then key, and the first five are kept.
   - `why` is "spelled like" plus the asked category, or "often used".
   - The first line names the entries with their counts, such as "Categories in use near goal: shop_goal (3), aim (12)."
5. **Time and cache.**
   - Both reads run within the request's remaining time budget. When the budget runs out first, the reply carries no `near_categories`, and the diagnostics part says that they were skipped for time.
   - The list of categories in use is cached per process, keyed on the store revision (store mode) or, outside the store, the generation of the graph rows that `usage.categories` reads (they are filled by a background drain and can lag the catalogue revision), so repeated short searches without a write read it once.
   - The scoped count is never cached, because it depends on the request.
   - The cache changes no entry. A parity case runs within the budget.

Rejected:
- **Vault-wide counts.** A project-scoped search would promise lines it cannot return.
- **Registered categories only.** A registered word that no statement carries is no help, and an unregistered word in use would be missed.
- **A new table of category counts.** The graph rows hold the counts already.

### D3. Closeness in meaning is a later step

Closeness in meaning through the embedding model is left for later. A source that runs only when a model is already loaded would give different replies on warm and cold processes. That breaks byte-for-byte parity. The later step computes category-word vectors at index time, so the source becomes deterministic, and it joins after spelling.

### D4. The save tools list the categories

`add_observation` and `edit_note` describe `category` with the text of `6168c179b7`:
- one statement can need several keys;
- check each clause, including conditions;
- a statement that both states something and sets a limit lists the two keys, primary first;
- one key per role;
- then the shipped core categories from the registry, and `schema.inspect` for the vault's own.

Only that text moves. The rest of that commit stays with its branch.

### D5. The frozen-reply check

Two replies to requests that exist today change. Both merge after 1 January.
- **The short category search.** It gains `near_categories` and a first-line clause. Putting the field behind an option would defeat it, because the agent that guessed the wrong word does not know to ask. Every such request carries `options.categories`, so Python serves it today (from the brief, unverified). The Rust port gets a parity case. Before merge, the Rust owner confirms the hand-back. Without that confirmation, this part waits.
- **The tool surface.** The save tool descriptions change the published tool surface and its digest once.

### D6. Real-model proof

Both runs are small and failure-first. They stay within the metered-spend rule and are recorded in the pull request without vault content.
- **The capture rerun.** Run the two-category capture cases of task 5.3 of `type-units-with-several-categories` on the base commit, then with the text of D4. Pass: the case that needs two categories gets two keys, primary first, and the single-category controls get no second key.
- **The search-again probe.** In a test vault with `aim` and `shop_goal` statements and no `goal` statement, an agent is asked for the owner's goals. On the base commit, record what the agent does. Pass: with `near_categories`, the agent searches again with a named category and reports its lines.

## Risks / Trade-offs

- The scoped count reads ids and categories of every unit the request would match for up to 64 categories. It is bounded by the time budget and runs only on short searches.
- The 16 most used categories are taken vault-wide, so a word heavily used in one project but rare overall is found only by spelling.
