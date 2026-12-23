# Proposal

## Why

A unit carries one or more open categories: `goal`, `requirement`, a vault's own `aim` or `menu_direction`.
A search can ask for one or several categories exactly, through `options.categories` or a `unit.category` filter, and it now lists every match with a total and further pages.
Categories do not know that they are related.
A bakery owner who asks for "all goals for the new shop" gets the `goal` lines and misses the lines filed under `aim`, `vision` or `menu_direction`.
The agent has to guess every word the owner ever used.

Merging such words as aliases would fix the miss and break the exact search, which must stay: an alias makes `aim` mean `goal` everywhere, for every reader.
What is needed is a relation between categories that a search follows only when it is asked to, and that says why it brought each extra line.

Three smaller gaps sit next to it:

1. A search for a category that the vault barely uses returns nothing, and the agent is left to guess the word the owner used.
2. A unit carries at most 8 categories (`MAX_CATEGORIES` in `semantic_units.py`). The number is arbitrary; it should be a guard against a runaway agent that no normal use meets, and the owner should be able to set it.
3. The save tools do not list the shipped categories or say when a line needs two. That text was written on another branch and has not shipped.

## What Changes

- **Two ties between categories.** `kind_of` (narrower to broader, such as `menu_direction` is a kind of `direction`) is followed to the end and is safe against cycles. `related` is symmetric and followed one step.
  The two tie kinds are entries of a shipped registry, `category-tie-kinds`, each with closed `direction` and `reach` attributes that code implements.
  The ties themselves live in their own registry, `category-ties`: a shipped pack under `src/evermatter/vocabulary/packs/core/` plus the vault overlay `_Schema/category-ties.yaml`, as domain ties do.
  **The shipped list of ties is empty.** With no ties, nothing changes.
- **Ties are read at search time.** Nothing stored changes, no page is re-read, and old notes are reached at once.
  A tie does not register the categories it names, so it never changes what the vault's own category list holds.
- **Exact stays the default.** A new opt-in search option, `widen_categories`, expands the asked categories through the ties before the search runs. It stays one search.
  Exact hits come first, then related hits, each with a plain reason such as "a kind of direction" or "related to goal". Related hits never push an exact hit out of a page.
  A widened search keeps the complete list: `total`, paging and the `more` value. Its reply adds the count of each tier.
- **A short category search names near categories.** When a search by category finds fewer than three matches, the reply names up to five categories in use in the vault that are near the asked one, with how many current statements carry each and why each is near: a tie, a close spelling, or a close meaning when an embedding model is already loaded.
  The list of categories in use comes from one grouped count over the existing unit rows.
- **The category limit becomes a store setting.** The limit of categories per statement moves from 8 to a store value, 32 by default and at most 64, kept in `_Schema/unit-limits.yaml` and changed through `memory_settings` as `categories_per_statement`. The parser and the save use the same value. The value is carried in the binding that every page holds, so a change of it, and the first start of this release, derive every page again; a stored line of 9 categories becomes a unit after a raise. Lowering is refused while a stored statement carries more.
- **The save tools list the categories.** `add_observation` and `edit_note` list the shipped categories and say when a line needs two, taking over the text written on `feat/units-subjects-and-time`.
- **A proof decides whether any tie ships.** About 50 questions such as "all goals and vision for project X" with the right lines marked, run read-only against a real vault, compare exact, widened and plain search. A tie ships only if it adds more right lines than wrong ones. If widening adds more wrong lines than right, the shipped list stays empty.

## Decided

Settled by the approved design and not reopened here: the two tie kinds and their reach, exact as the default, exact hits before related ones with a reason, an empty shipped list, and the proof as the gate for a non-empty one.
Settled in `design.md` and open to challenge: the registry and attribute names, the option name, the per-tier count, the threshold and field of near categories, where the category limit lives and its default, and that a widened request whose path cannot widen is served exactly with a sentence rather than refused.

## Constraints

- **Rust port parity.** Until 1 January the reply shapes of `search_memory` and the other tools are frozen. Every request that exists today gets the same reply, byte for byte, unless it sets `widen_categories`. Two deliberate exceptions, each Python-served and each with a parity case for the Rust port, are named in `design.md` (D10 and D12).
- The Rust search hands every request with a category option back to Python. `widen_categories` requires `options.categories`, so every widened request reaches Python. The Rust side later redoes the ordering, the reasons and the near categories, with one parity case per changed reply.
- No new stored rows, schema numbers or parsers. A change of the category limit re-derives pages through the existing binding, without a new parser version (D11).
- No category word is registered in the vault by this change. The tie registry is not part of the vault's category list, and the vocabulary Python hands the Rust side does not include it.
- Code branches only on registry-declared closed attributes (C4); no word lists in code (C6).
- The change merges after 1 January, in the programme's one pull request.

## Capabilities

### Modified Capabilities

- `vocabulary-promotion`: the category tie registries, the closed tie attributes, and that a tie re-reads no page and registers no category.
- `semantic-unit-retrieval`: exact as the default, the widened search, its tiers, reasons and complete list, and the near categories of a short search.
- `semantic-unit-language`: the store's limit of categories per statement, and that a change of it derives every page again.
- `command-surface`: the `categories_per_statement` setting, stored for the whole store.
- `portable-category-authoring`: the save tools list the shipped categories and when to use two.

## Impact

- Code: a new `category_ties` module beside `vocabulary_topics.py`; two packs; `find.py`, `unit_listing.py` and `commands.py` for the widened search and near categories; `semantic_units.py` and the page binding in `semantic_contract.py` for the limit; `memory_settings.py` and `_Schema/unit-limits.yaml`; `public_tools.py` for the option description and the save tool text.
- Replies: unchanged for every request that exists today, except the two named in D10 and D12, both after 1 January.
- Load: every change of the category limit, and the first start of this release, re-derive every page once through the existing path. One grouped count over unit rows on a short category search, cached until the unit rows change; tie expansion reads the in-memory registry snapshots and is bounded at 64 categories.
- Related work: points 5 and 6 of the approved design (the change mark and "rests on") belong to another owner and are not part of this change.
