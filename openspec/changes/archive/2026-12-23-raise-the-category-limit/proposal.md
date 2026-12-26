# Proposal

## Why

A unit carries at most 8 categories (`MAX_CATEGORIES` in `semantic_units.py`). The number is arbitrary. The limit should only stop a runaway agent, and normal use should never reach it.

The limit is part of the grammar. A line with 9 categories is stored as plain Markdown, not as a unit, so raising the limit changes what some stored pages derive.

## What Changes

- **The limit becomes 32.** `MAX_CATEGORIES` stays a fixed constant and is raised once, from 8 to 32. Nothing makes it configurable now. The fixed value can later become the default of a store setting without changing this design. This departs from the agreed language design, which said the limit becomes a setting: the owner chose a fixed 32 now, and a setting only if 32 ever gets in the way, because a per-store setting would need every parse site to know its store and a fixed value nobody reaches in normal use gives the same result. The parser and the save keep using the one constant, and the refusal texts already print it.
- **Only the pages that need it derive again.** No tool could save a list longer than 8, so only a hand-written page can hold one. On the first start of this release, a text pre-scan finds the stored pages with a category list longer than 8 and derives only those again. The trigger is a new `store_meta` key, `vault_store_category_limit`, that `vault_store/rederive.py` `read` reads. A vault outside the store gets the same pre-scan through a key in its lexical catalogue's meta table.
- **No identity changes.** The limit enters none of the page bindings, registry identities or generations, so no other page derives again and no embedding goes stale.
- **Rust moves in the same release.** `read_engine_unit_state.state` `max_categories` stays the only place the Rust side reads the limit, and it carries 32.

## Constraints

- This change merges in the release that carries the Rust port's move to 32. Until then the limit stays 8 in both engines.
- No new stored rows, schema numbers, parser version or setting. One `store_meta` key and one catalogue meta key are added. Both are rollback-safe, because an older release does not read them.
- The Rust facts below rest on the programme's brief and are unverified in this repository, except where marked otherwise.

## Capabilities

### Modified Capabilities

- `semantic-unit-language`: the limit of categories per statement is 32. A store derives again exactly the pages whose text holds a longer list than the limit it derived them under.

## Impact

- Code: `semantic_units.py` (the constant); `vault_store/rederive.py` (the key, `read`, `_due`, `settle`, `clear`, `record_derived_from_files`); the lexical catalogue reconcile in `lexstore.py` for vaults outside the store.
- Replies: a save of 9 to 32 categories now commits instead of being refused. A hand-written line of 9 to 32 categories becomes a unit. No other reply changes.
- Load: one pre-scan of the stored page text, in bounded batches on the store thread, plus the derivation of the few pages it finds. Reads stay served while it runs.
- Size: about 1.5 agent days on the Python side. Writing the pre-scan, its batches and the store-mode upgrade test is most of it. The Rust side belongs to the Rust owner and is not sized here.
