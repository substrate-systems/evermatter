# Design

## Context

Title lookup compiles an equality filter on the declared title field through the typed query compiler. A native projection index stores the raw text cell, and SQLite compares it with the bound title using binary collation. So the lookup matches only the exact bytes.

A native projection index is an expression index over the payload table. Each scalar gets rank, tag, band and key operands, built in `native_projections._expressions` and computed by a registered deterministic SQL function when the cell is not plain text. The projection plan descriptor stores each index key as a field and a direction. Its hash decides whether a build is needed. `begin_missing` starts a first build for a collection with no projection. A changed plan otherwise builds only on a governed manifest revise.

`vault.title_key` already defines the vault's title comparison: NFC, trimmed, lowercased with `str.lower`. It deliberately does not casefold, so that titles such as "Straße" and "Strasse" stay distinct.

The Records load target covers store collections of up to 100,000 rows and filtered pages of up to 100 results ([Records load target](../../specs/records/spec.md#requirement-records-records-its-load-target)).

No row of the primary-source roster covers storage-key normalization. This design reuses the store's own expression-index machinery instead.

## Decisions

1. **One folding rule.** `title_fold_v1(text)` returns `vault.title_key(text)` with every run of Unicode whitespace collapsed to one space. It lives in one function, and its name carries the version. Changing the rule needs a new version and a rebuild.
2. **A derived folded index.** When a manifest declares `title_lookup`, the projection plan adds one internal index key on the title field with `fold: title-v1`. A manifest cannot declare `fold` in `indexes:`. A key without `fold` serializes as before, so the plan hash of every collection without `title_lookup` stays the same.
3. **One expression for writes and reads.** The folded key operand is `exomem_title_fold_v1(cell)`, a deterministic SQL function registered wherever `exomem_native_operand_v1` is registered. The index declaration and `read_relation` share that expression text, so SQLite uses the index.
4. **An internal folded equality.** Title lookup compiles a `folded_eq` filter. Its index proof accepts only a key with the same fold, and the compiler folds the literal with the same Python function. The public query language does not accept `folded_eq`. Ordinary equality keeps byte-exact semantics.
5. **Rebuild on a changed derived plan.** `begin_stale`, beside `begin_missing`, compares the plan derived from the current manifest under the running code with the ready plan. When they differ and no candidate builds the derived plan, it starts a query-only rebuild. The serving store thread schedules it through `backfill_due`, which runs the existing bounded batches. The old ready plan serves ordinary queries until atomic publication. A failed rebuild keeps the old plan ready and waits for a governed revise, as a failed first build does.
6. **Honest coverage during a rebuild.** Title lookup requires the folded key on the title field in the ready plan. A collection without it counts as incomplete, which the summary reports as not yet set up. The page recheck compares folded forms, and the cursor binds the folded title, so equivalent spellings resume the same page.
7. **A simpler manifest rule.** `title_lookup` no longer requires a declared one-field index on the title. Declared indexes keep serving ordinary queries.

## Scale

A title seek remains one index interval per collection, and the statement count of a lookup does not change. Each write to a title-declared collection adds one function call for the folded key. A rebuild copies payload cells in the existing batches of at most 500 rows or 4 MiB. The proof measures lookup latency before and after at both published sizes, the write cost of a title-declared collection before and after on the same instrument, and the rebuild duration at 100,000 rows.

## Release and undo

Ordinary release ships the change. After the upgrade, each existing title-declared collection rebuilds its projection once in the background. During that rebuild its lookup reports the collection as not yet set up.

Reverting to an earlier release is not clean. An earlier release rejects a plan descriptor that carries `fold`, so ordinary queries on a rebuilt title-declared collection refuse until a later release is installed again. Collections without `title_lookup` are unaffected. The undo is the next forward release, not a downgrade. The release notes say so.

## Proof

- The public MCP workflow finds "The Glass Harbor" from "the glass harbor" and from "The  Glass Harbor  ", and returns the stored spelling.
- "Straße" does not match "Strasse".
- An existing collection with the exact index rebuilds after upgrade. While it rebuilds, the lookup reports it as not yet set up, and ordinary queries keep working.
- A collection without `title_lookup` keeps its plan hash and does not rebuild.
- Ordinary equality on the title field stays byte-exact.
- The same workflow runs on the published wheel.
