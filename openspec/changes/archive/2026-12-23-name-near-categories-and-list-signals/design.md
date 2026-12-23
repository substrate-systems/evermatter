# Design

## Context

- **Exact search and the complete list.** `options.categories` matches any of a unit's categories exactly, after alias resolution. Where the complete list runs, an owner's exact-plan unit search reads the whole eligible list before it cuts a page, and the reply carries `total` (`unit_listing.py`). Restricted callers, the governed projected path, page searches and searches with relation, person or dimension checks keep their ordinary page.
- **Categories in use.** `vocabulary/usage.py` `categories()` counts units per category from the graph's unit rows: the primary category and each further one, resolved through aliases. It keeps only registered keys (`key in snapshot.entries`), counts the whole vault, and has no cache. The store's `semantic_units` rows, which the complete list counts, hold the same labels without the graph.
- **The save tool text.** Commit `6168c179b7` on `feat/units-subjects-and-time` adds `_CATEGORY_HELP` in `public_tools.py` and uses it as the `category` description of `AddObservation` and `EditNote`. Task 2.4 of `connect-units-to-subjects-sources-and-time` on that branch asks for a rerun of the two-category capture cases. Those are the cases that task 5.3 of the archived `type-units-with-several-categories` ran: one statement needing two categories and single-category controls.
- **Rust (unverified here, from the programme's brief).** The Rust search hands every request with a category option back to Python.

## Goals / Non-Goals

**Goals**
- An agent whose category word finds little learns which words the vault uses, with counts it can trust for this request.
- The reply is the same in both engines and on warm and cold processes, whenever both finish within the request's time budget; a request that runs out of budget leaves the field out and says so in diagnostics.
- An agent can ask which categories the vault uses, with counts for its own scope, before it guesses a word.
- The save tools tell the agent the shipped categories, when to list two, and how close categories differ.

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
   - The categories in use are the categories that statements carry, read from the store's unit rows, the same table that the counts read, within the caller's released parents in the search's scope (`usage.categories_in_use`). They need no graph, so a process's first search can name them. A unit counts once under each key that its categories resolve to.
   - Unregistered keys stay, because open categories are valid unregistered and the owner's word may be one. Only keys that pass the category parser (`canonicalize_category`) count, so a stored heading label that no search can name, such as a dated log heading, never joins the candidates.
   - A heading is not a statement's category. A rich unit with no category written takes its heading as its primary, which then equals its kind; that primary counts only when the registry registers it as a category, so `## Observations` or `## Counts` in every note never joins the candidates. A rich unit whose written category is exactly its own heading's key reads the same way and counts under its later categories alone.
   - The candidates are the categories within close spelling of an asked category, plus the 16 most used in the vault by that read's count, then key.
   - Categories that an accepted tie adds come first (`relate-signals-and-widen-search` D11).
   - An asked category is never a candidate. The pool is cut at 64 by source, vault count, then key, the bound of a shortcut list.
2. **Counts.**
   - Each candidate gets one store count, at most 64 per request. It is the `COUNT` that the complete list already makes for its total, on the same read: the request with its category shortcut set to that candidate, through its category and kind clauses, the filter columns it needs, its scope, its parents and its released parents. It reads ids, categories and page columns only, never a unit's text.
   - The store counts only a request whose list it counts exactly: an empty query, an exact category plan, and filters that the catalogue resolves exactly. A request with query text, or a filter the store cannot resolve exactly, gets the candidates with `count` null, a first line that says they were not counted, and `near_categories_not_counted` in diagnostics.
   - A candidate with a count of zero is dropped. So a project-scoped search names only categories it can return, with counts it can return.
3. **Close spelling.** Two resolved keys are close when they share a whole underscore-separated part of at least three characters (`goal` and `shop_goal`). They are also close when their edit distance is at most 1 where the shorter key has at most five characters, and at most 2 otherwise. Every length and distance counts Unicode code points, never bytes or UTF-16 units, so the Rust port counts `chars()`. Edit distance and splitting on `_` port byte for byte. A similarity ratio would depend on the library.
4. **Order and reasons.**
   - Sources come in this order: accepted tie, spelling, use. A candidate reached by several keeps the first.
   - Entries sort by source, count descending, then key, and the first five are kept.
   - `why` is "spelled like" plus the asked category, or "often used".
   - The first line names the entries with their counts, such as "Categories in use near goal: shop_goal (3), aim (12)."
5. **Time and cache.**
   - The read of the categories in use and the counts run on a clock of their own: at most 1.5 seconds (`COUNT_SECONDS`), ending `DELIVERY_RESERVE_SECONDS` before the request's deadline (`request_budget.leaving` then `capped`). A call that binds no budget, as REST and the command line do, gets a clock of 1.5 seconds (`bound_to`). The clock is checked before each count.
   - When the clock runs out before any count, the reply carries no `near_categories`, and diagnostics say `near_categories_skipped_for_time`. When it runs out part way, the counted candidates keep their counts, the rest follow with `count` null, and the first line and diagnostics say so.
   - When the store cannot serve the read of the categories in use, the search gets no `near_categories` and `near_categories_unavailable` in diagnostics. That happens only while the store itself cannot answer the search's own read, such as while it is still being built, so a first search that the store answers also names its near categories.
   - A count that the store cannot plan, or a registry it cannot read, leaves the counts out as unavailable and never fails the search.
   - The list of categories in use is cached per process, keyed on the store snapshot's revision, the scope, the released parents and the registry digest. The read takes the revision on the same snapshot first and reads no unit when it is unchanged, so repeated short searches without a write read the units once.
   - The scoped counts are never cached, because they depend on the request. A cached search keeps the means to count with its entry, valid while the entry is current.
   - The cache changes no entry. A parity case runs within the budget.

Rejected:
- **Vault-wide counts.** A project-scoped search would promise lines it cannot return.
- **A union search paged through the complete list.** The first build counted by reading every unit of the union a page at a time. Its cost grew with the vault for each request, it could spend the time the reply needs, and it had no bound where no budget was bound.
- **Registered categories only.** A registered word that no statement carries is no help, and an unregistered word in use would be missed.
- **A new table of category counts.** The store's unit rows hold the counts already.
- **The graph's unit rows.** The first build read the categories in use there. A process's first search found them unproven and named nothing, and they hold a heading's label as a unit category once per note that has the heading.

### D3. Closeness in meaning is a later step

Closeness in meaning through the embedding model is left for later. A source that runs only when a model is already loaded would give different replies on warm and cold processes. That breaks byte-for-byte parity. The later step computes category-word vectors at index time, so the source becomes deterministic, and it joins after spelling.

### D4. The save tools list the categories

`add_observation` describes `category` with the text of `6168c179b7`, and `edit_note` points to it instead of repeating it, so the text is sent once:
- one statement can need several keys;
- check each clause, including conditions;
- a statement that both states something and sets a limit lists the two keys, primary first;
- one key per role;
- then the shipped core categories from the registry, and `schema.inspect` for the vault's own.

Only that text moves. The rest of that commit stays with its branch. D8 adds the contrasts to it.

### D5. The frozen-reply check

Two replies to requests that exist today change. Both merge after 1 January.
- **The short category search.** It gains `near_categories` and a first-line clause. Putting the field behind an option would defeat it, because the agent that guessed the wrong word does not know to ask. Every such request carries `options.categories`, so Python serves it today (from the brief, unverified). The Rust port gets a parity case. Before merge, the Rust owner confirms the hand-back. Without that confirmation, this part waits.
- **The tool surface.** The save tool descriptions, with their contrasts, and the `list_categories` option change the published tool surface and its digest once. A `list_categories` reply is new and changes no existing request.

### D6. Real-model proof

Both runs are small and failure-first. They stay within the metered-spend rule and are recorded in the pull request without vault content.
- **The capture rerun.** Run the two-category capture cases of task 5.3 of `type-units-with-several-categories` on the base commit, then with the text of D4. Pass: the case that needs two categories gets two keys, primary first, and the single-category controls get no second key.
- **The search-again probe.** In a test vault with `aim` and `shop_goal` statements and no `goal` statement, an agent is asked for the owner's goals. On the base commit, record what the agent does. Pass: with `near_categories`, the agent searches again with a named category and reports its lines. Each run starts a fresh server process, so its first search is the one that must name the near categories, and the vault's notes keep their statements under scaffold headings, none of which may come back as a near category.

### D7. A list of the categories in use

`search_memory` gains `list_categories: true` in `options`. The reply carries `categories_in_use` instead of hits: each counted category that the units matching the request carry, with its count.
- **Candidates.** The list counts the 64 most used categories in use, by vault count then key, from the same cached categories that statements carry that D2 reads (`usage.categories_in_use()`). A request that also names `categories` counts those, as named, instead.
- **Counts.** Each candidate gets the same store count as in D2, one per candidate within the request's own filters, scope and caller, at most 64. The list runs its search over the named candidates, an exact plan, so it counts a request with only a scope. More than 64 named categories are refused with `INVALID_ARGUMENT` instead of being cut, and a request whose named categories are all invalid names is refused saying so.
- **Order and size.** Entries sort by count descending, then key, and a zero count is left out. `categories_beyond_pool` says how many categories in use lie beyond the 64, and the first line says to name them in `categories` to count them. The list does not page, so a `more` value with `list_categories` is refused with `INVALID_ARGUMENT`, naming that fix.
- **Where it runs.**
  - The list runs only where the complete list runs, like near categories. A restricted caller gets no counts and a first line that says the list is not available to it. A search that checks relations, people or dimensions on its hits, or asks for pages or passages, gets no counts and a first line that says why.
  - A request with query text is refused with `INVALID_ARGUMENT`, because a search by meaning has no true count. The fix is to leave out the text.
- **Time and parity.** The counts run on the clock of D2. When it runs out, the reply lists what was counted, `categories_not_counted` says how many candidates were not, and the first line says so, so the agent knows the list is partial. When the categories in use cannot be read, `categories_beyond_pool` and `categories_not_counted` are null, never 0. The vault-wide remainder reads "less used in the vault". It uses no model, and gives the same bytes in both engines.

Near categories and the list read the same cached categories in use and count through the same store count.

Rejected:
- **`schema.inspect` of `categories`.** It counts the whole vault and only registered keys. A project-scoped question would get counts it cannot return.
- **Paging the list.** A vault with more categories in use than the pool is better served by naming the rarer ones in `categories` than by pages of rare words.
- **An implicit "has a category" unit filter.** The first plan ran the list as a unit search with `unit.category` `$exists`, so that the complete list would apply to a request with only a scope. The filter planner gives `$exists` no candidate seed and checks it on each hit, so that plan is not exact and the complete list never runs. Giving `$exists` a seed would change the planner that every unit filter search and the complete list depend on, for one option. The union count over named candidates needs no planner change.

### D8. The save tools tell close categories apart

The `category` description adds, after each shipped core category that carries one, a one-line `contrast` from the shipped `categories.yaml` pack, such as that a goal has an end and a lasting direction is not a goal.
- The lines are pack data, so no wording sits in code (C4, C6). The scaffold no-leak test covers them.
- Only shipped entries carry `contrast`. The vault overlay's loader is unchanged, so an older release still reads every overlay after a rollback.
- A vault's own categories keep their `teach` line, served by `schema.inspect`, not by the tool text.
- The pack fills `contrast` for `goal` and for the core pairs that the capture runs of D6 show agents confuse. The runs showed one: a stated fact with a limit drawn from it, filed under `constraint` alone. So `fact` and `constraint` both say that such a line lists fact then constraint. The wording is reviewed with the pack, not in code review.

Rejected:
- **Contrasts in Python strings.** C6 forbids word lists in code, and the text would drift from the registry.
- **Changing the `teach` lines.** Profile blocks serve `teach`, so their replies would change too.

## Risks / Trade-offs

- The scoped counts are up to 64 `COUNT` queries over the category and parent indexes. They are bounded by their 1.5-second clock and run only on short searches and lists.
- The 16 most used categories are taken vault-wide, so a word heavily used in one project but rare overall is found only by spelling.
