# Design

## Context

- `MAX_CATEGORIES = 8` (`semantic_units.py`) bounds `parse_categories`. A compact line over the limit stays plain Markdown. Under validation it carries a `too_many_categories` error that refuses the save. A rich block falls back to its title category with the same error. The remediation texts already print the constant.
- No tool can save a line over the limit, so a stored line with more than 8 categories was written by hand.
- Store mode re-derives pages in `vault_store/rederive.py`. `read` reads the store's `store_meta` keys and reports a store whose parser, owner objects or admission rules are behind as `unknown`. `settle` then derives every page again in bounded batches. A full pass is the price of a parser version change.
- A page's generation (`semantic_index.parent_generation`) binds the parser version, the core registries' hashes (`_registry_hashes`, through `current_registry_identity`), the page's source hash and its identity. The lexical catalogue reconcile (`lexstore.py`, `generation_current`) and the embedding publication (`embeddings.py`, `EmbeddingPublication.current`) compare against these.
- Rust (unverified here, from the programme's brief): the Rust parser enforces the same limit of 8. The Rust side reads the limit from `read_engine_unit_state.state` `max_categories`, which is set from `semantic_units.MAX_CATEGORIES`. A copy of that file on the Rust owner's branch confirms where the value comes from. The file is not in this repository.

## Goals / Non-Goals

**Goals**
- Normal use never meets the limit.
- A stored hand-written line of 9 to 32 categories becomes a unit without deriving every page.
- No page identity, generation or embedding changes.

**Non-goals**
- A setting, a vault file or a per-store value for the limit.
- Any other parser change.

## Decisions

### D1. A fixed constant, raised once to 32

`MAX_CATEGORIES` becomes 32 and stays a constant. 32 is four times the old limit and far beyond what one statement needs. It still stops a runaway agent from turning one line into a list of every key it knows. The bound of a shortcut list, `structured_filters.MAX_LIST_VALUES` (64), stays higher, so a search can still name every category of one unit and more.

Rejected:
- **A setting.** It would make the limit part of each store's state, so every engine and every derivation would have to read it and agree on it. It would also need a lowering rule. Nothing asks for different limits per store.
- **No limit.** One line could carry hundreds of categories and inflate the category rows of the graph and the catalogue.

### D2. Derive again only the pages that hold a longer list

The upgrade derives again exactly the stored pages whose text holds a category list longer than 8.

- **The trigger.** A new `store_meta` key, `vault_store_category_limit`, records the limit that the store's rows were derived under. `rederive.read` reads it with the other keys. A store without the key was derived under 8. `Registry` gains `category_limit_behind`, true when the recorded value differs from `MAX_CATEGORIES`. It does not change `state`, so status stays current and answers stay served: until its page derives again, an affected line is what it was before, plain Markdown.
- **The schedule.** `_due` reports a batch as owed when the store is current but `category_limit_behind` is true. `settle` runs the full pass first whenever one is owed. Otherwise it runs a limit batch.
- **A limit batch.** It walks the same page domain as the full pass (`_page_domain`: the stored pages, and the catalogue pages and identities of files the store does not own, such as Markdown outside the managed root), up to `BATCH_PAGES` paths in path order after the cursor `vault_store_category_limit_pass`. It reads each page's bytes from the derivation's own source (`read.page_source`: the store for a stored page, the disk for any other). A pre-scan keeps each page with a category list of more than 8 comma-separated elements, either the bracketed list of a compact unit line or the `category` row of a rich unit block, the two forms that `parse_categories` reads. It derives the kept pages through `derive.rederive_pages` in the batch's transaction. Then it moves the store revision when it derived a page, and saves the cursor. The batch that reaches the end records `vault_store_category_limit` as `MAX_CATEGORIES` and drops the cursor. A false positive in the pre-scan only derives one page more than needed, because the parser decides.
- **Other writers of the key.** `record_derived_from_files` records the key, because migration derives every page under the current constant. `clear` drops both keys with the rest.
- **A full pass carries its limit.** The limit enters no generation, so an older build's full pass cursor stays valid in this build, and the pages before it were derived under the older limit. Each full pass cursor therefore carries `category_limit`: this build's limit when the pass started here, the resumed cursor's otherwise, and 8 when a resumed cursor records none. The last batch records that limit as the key. A pass that resumed an older build's cursor thus leaves the store behind, and the limit batches then scan every page.
- **The end state.** For the Rust owner and any other reader, a store whose rows reflect this build's limit holds `vault_store_category_limit` = `MAX_CATEGORIES` and no `vault_store_category_limit_pass` key.

Rejected:
- **Bumping `PARSER_VERSION`.** It derives every page of every store and changes every generation, so every embedding goes stale.
- **Carrying the limit in the page binding.** Same cost as a parser version change, through the identity sites in D3.
- **Deriving lazily when a page is next written.** A hand-written line would stay plain Markdown indefinitely, and pages written before and after the release would disagree.

### D3. The limit enters no identity

Every binding and identity site that the change could touch, and whether the limit enters it:

| Site | Limit enters it |
| --- | --- |
| `semantic_index._registry_hashes` | no |
| `semantic_index.current_registry_identity` | no |
| `semantic_index.parent_generation` and the generation stored on every sidecar row | no |
| `lexstore.py` catalogue reconcile, `generation_current` | no |
| `embeddings.py` `EmbeddingPublication.current` | no |
| `semantic_drain.preparation_policy` | no |
| `vault_store/rederive.py` `_generation` (cursor attestation) | no |

So a page whose text does not change keeps its generation. A page that the limit batch derives again also keeps its generation, because its bytes, parser version and registries are unchanged. Its unit rows change. The test of task 2.3 shows that a new unit gets its lexical, graph and vector rows through the existing derivation and vector debt. The store-mode vector path stamps each page by its bytes alone, so it does not see the new unit. The limit batch therefore records vector debt for exactly the pages it derived, through the drain's existing per-page debt (the owed stamp, `vectors.owe`), with no new table. No other page's vectors change. The debt is written in the batch's transaction; a failure to write it is logged and the batch still commits, because rolling the batch back would fail again on every tick.

### D4. Vaults outside the store

A vault whose pages the store does not hold is indexed by the lexical catalogue reconcile. The catalogue's `meta` table gains the key `category_limit`. When it differs from `MAX_CATEGORIES`, the reconcile treats each walked page whose bytes pass the same pre-scan as moved and parses it again. The caller writes the key with its other meta rows once the walk completes. A missing key counts as 8.

On a real release upgrade this reread does not run: `_seed_from_live` refuses a catalogue that another release built, so the rebuild parses every page under the new limit anyway. The per-page reread is kept for a build whose release stamp does not move with its code, such as an editable install, where the seed reuses the live catalogue. It costs one pre-scan per walked page only while the recorded key differs, and the build's stamp then records the new limit.

### D5. Rust

`read_engine_unit_state.state` `max_categories` stays the only source of the limit on the Rust side, and it carries 32 after this change. The Rust parser and the Rust save use it as Python does. A parity case covers a 9-category compact line, a 9-category rich block and a 33-category save, under the old limit and the new one.

## Risks / Trade-offs

- The pre-scan reads every stored page's text once. It runs in bounded batches on the store thread, like the full pass, and derives only the pages it keeps.
- After a rollback to an older release and an upgrade again, the key still reads 32 from before the rollback. Pages that the older release derived again under 8 in the meantime, by a write or its own full pass, are not scanned again: their longer lists stay plain Markdown until the page is next written. A full pass that the older release left unfinished is the exception, because its cursor records no limit (D2).
- After a rollback, an older release ignores both keys. The few pages derived under 32 keep their new units until they are written again, and the older release then parses them under 8. Reads in the older release still serve those rows.

## Migration

First start of this release: the limit batches run once, as D2 describes, and then record the key. Nothing is rewritten by hand.
