# Tasks

This change merges in the release that carries the Rust port's move to 32 (task 3.1). Every task proves itself with a test in temporary state.

## 1. The constant

- [ ] 1.1 Red first: a save of a 9-category statement is refused with `too_many_categories` today. Raise `MAX_CATEGORIES` to 32. Check: a 32-category save commits. A 33-category save is refused, naming element 33 and the limit 32. The compact and rich diagnostics print 32.

## 2. Store-mode upgrade

- [ ] 2.1 Red first, store-mode upgrade test: build a store under 8 with a hand-written page that holds a 9-category compact line (no unit), a hand-written page with a 9-category rich block, and ordinary pages. Start this build. Check: `read` reports `category_limit_behind` and `state` current. The limit batches derive exactly the two pages, the compact line becomes a unit with all 9 categories in order, and the rich block keeps every category. `vault_store_category_limit` reads 32 and the cursor key is gone. No other page derives again.
- [ ] 2.2 Add `vault_store_category_limit` and `vault_store_category_limit_pass` to `rederive.py`, read the first in `read`, and schedule the limit batch in `_due` and `settle` after any owed full pass. `record_derived_from_files` and the full pass's last batch record the key, and `clear` drops both. Check: a store interrupted mid-scan resumes at the cursor. A full pass that ends records 32 and owes no limit batch.
- [ ] 2.3 Prove D3: every page's `parent_generation`, the catalogue's `generation_current` and `EmbeddingPublication.current` are unchanged across the upgrade, and no vector of an unaffected page changes. The new unit from task 2.1 becomes reachable by meaning search. If the vector path does not see it, record vector debt for the derived pages only, through the existing per-page debt.
- [ ] 2.4 Add the catalogue `meta` key `category_limit` for vaults outside the store (D4). Check: the reconcile parses again only the pages that pass the pre-scan, then writes 32.

## 3. Rust and delivery

- [ ] 3.1 With the Rust owner: confirm that `read_engine_unit_state.state` `max_categories` is still the Rust side's only source, and that the Rust parser and save move to 32 in the same release. The Rust behaviour is unverified here until they confirm it.
- [ ] 3.2 Add the Python side of the parity case of D5: a 9-category compact line, a 9-category rich block and a 33-category save, under 8 and under 32.
- [ ] 3.3 Add one file under `user-notes/`.
- [ ] 3.4 Run the scoped tests, the OpenSpec strict gate and the public-artifact privacy gate.
