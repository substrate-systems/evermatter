# Design

## Context

Title lookup compiles an equality filter on the declared title field through the typed query compiler. A native projection index stores the raw text cell, and SQLite compares it with the bound title using binary collation, so the lookup matches only exact bytes.

A native projection index is an expression index over the payload table. Each scalar gets rank, tag, band and key operands, built in `native_projections._expressions`. A deterministic SQL function computes them when the cell is not plain text, for example when the value is escaped or sits in the residual column. The plan descriptor stores each index key as a field and a direction. `_plan` validates a stored descriptor again through `normalize_indexes`. `typed_storage.ready_layout` reads the ready plan for every native row read and write. Every new collection publishes a legacy plan first and reaches its native plan through `native_migrations._template`.

SQLite needs every function used in an index expression to be registered on any connection that writes the table or runs `integrity_check`. A release that lacks the function cannot write the collection and fails `integrity_check` for the whole database.

`vault.title_key` defines the page-title comparison: NFC, trimmed and lowercased with `str.lower`. It deliberately does not casefold, so "Straße" and "Strasse" stay distinct. `str.lower` and `unicodedata` follow the interpreter's Unicode database version.

The Records load target covers store collections of up to 100,000 rows and filtered pages of up to 100 results ([Records load target](../../specs/records/spec.md#requirement-records-records-its-load-target)).

No row of the primary-source roster covers storage-key normalization. This design reuses the store's own expression-index machinery. A separate key table maintained in each write transaction was considered. It needs its own schema migration, every write path and its own revert story, so it is not simpler.

## Decisions

1. **A frozen folding rule.** `title_fold_v1(text)` applies NFC and `str.lower`. It then replaces every run of characters for which `str.isspace()` is true with one space, and trims the result. It does not casefold. The function stands alone and does not call `vault.title_key`, so a change to page-title matching cannot move stored keys. The plan descriptor records `unicodedata.unidata_version` with each folded key.
2. **A derived folded index.** When a manifest declares `title_lookup`, the native projection plan adds one internal single-key index on the title field with `fold: title-v1`. A manifest cannot declare `fold` in `indexes:`, and the derived index does not count toward the declared-index budget. A key without `fold` serializes as before, so the plan of a collection without `title_lookup` is unchanged. Every place that forms a native plan derives the folded key from the manifest: the native conversion at create (`native_migrations._begin`), a governed revise, and a targeted build. A legacy plan carries no folded key, because only a native plan serves title lookup.
3. **One expression for writes and reads.** The folded key operand is `exomem_title_fold_v1`. It takes the same cell-decoding arguments as `exomem_native_operand_v1`, so escaped and residual titles fold too. It is registered wherever `exomem_native_operand_v1` is registered. The index declaration and `read_relation` share the expression text.
4. **An internal folded equality.** Title lookup compiles a `folded_eq` filter. Its index proof accepts only a key with the same fold, and the compiler folds the literal with `title_fold_v1`. The public query language does not accept `folded_eq`, and ordinary equality stays exact.
5. **Targeted builds.** The store compares the folded keys of a title-declared collection's derived plan with those of its ready native plan, including the recorded Unicode version. It checks once per writer handle, following `reference_index.seed_missing`, and again whenever a build of that collection publishes or fails. When the derived plan has a folded key that the ready plan lacks, or records another Unicode version, it starts a query-only build of the derived plan. The trigger only adds folded keys. Only a governed revise removes one. It skips the collection while a candidate of any kind is building, and while a failed mapping holds the same derived plan. The serving store thread runs the build through the existing bounded batches. The old plan serves ordinary queries until atomic publication. A failed build keeps the old plan ready. The build records its failure cause, a closed code with the failing row's item key where one applies, in the existing `store_meta` table under a per-collection key in its own prefix namespace. A publish removes the entry. No schema changes. Existing readers of `store_meta` select named keys, so releases that do not know the key ignore it. The key stays out of the store head hash and the published-replica evidence.
6. **Statuses the caller can act on.** Title lookup uses a collection only when its ready plan has a folded key under the running Unicode version. A collection that is building, or waiting for a build, counts as being prepared: the summary says the title index is being prepared and to retry shortly. A failed build counts as failed: the summary states the recorded cause and the change that clears it, such as shrinking an oversized row, and then a manifest revise. It names a row's item key only for a collection that passed whole-row admission and natural-key release. The lookup reads every cause it needs in one statement. A reader says that its Unicode version differs, instead of asking for a retry, only when its version matches neither the ready plan nor a building or waiting candidate. Otherwise a build under its version is coming, and it reports the collection as being prepared. A collection without a declaration keeps the existing not-set-up answer, which names only the `title_lookup` declaration. The page recheck compares folded forms, and the cursor binds the folded title.
7. **Simpler inputs.** `title_lookup` no longer requires a declared index on the title. Declared indexes keep serving ordinary queries. A title that folds to an empty string is refused as invalid input. Tool and declaration descriptions say the lookup ignores case and spacing. The filter alternative that title-lookup refusals suggest explains that an `eq` filter matches exact text.

## Delivery in two releases

1. **Release N, dark machinery.** It registers `exomem_title_fold_v1`, accepts and builds `fold` keys in stored plans, and compiles `folded_eq`. It accepts a `title_lookup` declaration without a declared title index, and its exact lookup counts such a collection as not set up. It records build failure causes. It derives no folded key, so its add-only build trigger finds nothing to do, and its title lookup keeps the exact eligibility. The store changes only when someone saves a `title_lookup` manifest without a declared index. v0.214.0 refuses that manifest, so such a collection cannot go back from N to v0.214.0.
2. **Release N+1, switch-over.** It derives the folded key from `title_lookup`, switches title lookup to `folded_eq` with the new statuses, and updates the descriptions.

A downgrade from N+1 to N keeps every collection readable and writable, because N understands the folded plan and accepts every manifest that N+1 accepts. A store rebuilt under N+1 and taken back to v0.214.0 or earlier cannot read or write its title-declared collections, and `integrity_check` fails for the whole store. Only stores with title-declared collections are exposed, and title lookup first shipped in v0.214.0. The undo for N+1 is a downgrade to N. The release notes of N+1 say so.

## Interpreter changes

This affects only titles that contain a character whose case mapping, NFC form or whitespace class changed between Unicode versions.

A writer on another Python version folds new writes with its own Unicode data while the ready plan records the old version. Readers on the writer's interpreter ignore that collection until the rebuild publishes, and the rebuild folds every key again from the payload cells. A reader on the old interpreter, such as a process that opens a published replica on another machine, still matches the recorded version. It can search keys that the new writer folded differently until the rebuild publishes. After that, it reports that its Unicode version differs until it runs the new interpreter. Until the rebuild publishes, `integrity_check`, and with it snapshot validation, can report the affected rows as missing from the index.

Only one process holds the store's writer lease at a time. Two writers on different interpreters that hand the lease back and forth rebuild once per handoff. Refusing writes would not prevent any of this: the payload cells already hold the titles, and `integrity_check` reads them through the reader's own fold. The design accepts these costs.

## Scale

A title seek remains one index interval per collection, and the statement count of a lookup does not change. The build trigger reads the title-declared collections once per writer handle, not on every scheduling tick. Each write to a title-declared collection adds one function call. Each read through its relation can evaluate the folded column too. The proof measures, before and after on the same instrument and at both published sizes:

- title lookup latency;
- the write cost of a title-declared collection;
- an ordinary filtered query on a title-declared collection;
- the build duration at 100,000 rows.

## Proof

- The public MCP workflow finds "The Glass Harbor" from "the glass harbor" and from "The  Glass Harbor  ", and returns the stored spelling. "Strasse" does not match "Straße".
- A title in the residual column or an escaped cell folds and matches.
- An existing collection with the exact index builds after upgrade. While it builds, the lookup reports it as being prepared, and ordinary queries keep working. A failed build reports the revise.
- A store created by an earlier release keeps the plans of its collections without `title_lookup`, and those collections do not rebuild.
- A store with folded plans, including a collection created under N+1 without a declared title index, opens, writes and passes `integrity_check` under release N.
- A collection created while the service runs is searchable as soon as its first rows commit.
- A build that fails on an oversized row reports that cause, and the store does not retry the same plan on restart.
- Ordinary equality on the title field stays exact.
- The changed tool text passes the tool-selection check on an approved subscription model.
- The same workflow runs on the published wheel.
