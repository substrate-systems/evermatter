## Context

References resolve at read time. After a commit, the writer opens a read session and reports values that do not resolve. The inverse index holds, for each source row, the key text or row ref that each reference names. Retract is the only operation that takes a row out of current state. An update can change a row's natural key when the row has an explicit item key.

## Goals / Non-Goals

**Goals**

- An owner can ask that new values of one reference name a row.
- Validation and preview refuse what commit refuses, with the same code.
- A refusal reveals nothing about a collection, field or row that the writer cannot read.

**Non-Goals**

- A guarantee that every enforced value always resolves. A writer who cannot read the referring collection can still retract a target (D4).
- Cascading retracts or updates, and setting a reference to empty.
- Enforcement for `link` fields, which name pages.
- SQLite foreign keys. They cannot express a natural key held as text, a release decision, or a target in the same table.

## Decisions

### D1. Enforcement is a flag on the reference

`references: {collection: <ref>, enforce: true}`. The default is absent, and `false` means the same as absent. It is a property of the reference, not of the collection, because one row can hold a strict reference and a loose one.

### D2. Only a new value is checked

The check covers an inserted row, a revived row, and an update that changes a field the reference reads. An update that leaves those fields alone is never refused. SQL foreign keys work the same way. Without this rule, a target that was later withheld or retracted would block every other edit of the rows that name it.

A value that no released row holds is refused with `REFERENCE_NOT_FOUND`. The refusal names the reference and the value that the caller sent. A withheld target and a missing one read the same.

### D3. One check, in two places

One function takes the source rows and answers which values name no row. It reads on the writer's own connection and decides releases as a read, because the writer only reads the target. A target that the writer can read but not write is therefore a valid target.

- **While the candidate is prepared.** Append, update, triage and bulk planning call it, so validation and preview give the commit's answer. Keys of rows in the same request count as present.
- **Inside the write transaction, after its row writes.** This is the authority. It catches a target that left between the two steps, and it lets a row refer to itself or to another row of its batch. A value that passed the first check and fails here refuses the request as a moved basis, so a retry plans it again.

`bulk_upsert` and imports reject the row, not the batch, and `on_reject` decides as it does for any other rejection. When a rejected row was another row's target, the check runs again until nothing changes. Import preview counts these rows in `would_reject`, within its existing time budget and coverage report.

### D4. A target that is still named cannot leave

After the row writes of a transaction, the writer looks up each key that the transaction removed: the natural key and the row ref of a retracted row, or the old natural key of a re-keyed one. Row refs survive a key change, because the item key stays. When an enforced reference still names such a key, the transaction is refused with `RECORD_STILL_REFERENCED`.

The order matters. A row that names only itself can be retracted, and a batch can re-key a parent together with its children.

Only references that the writer may read in full are consulted: the collection, the declaring field and every mapped field. A referring row that the writer may not read does not block and is not mentioned. The retract then succeeds, and the hidden row reads `unresolved`. Refusing instead would reveal that the row exists, and the writer could not act on the refusal.

The refusal lists up to 20 referring rows by collection and item key. When there are more, it says that there are at least that many. It stops deciding releases there, so a target with very many referring rows costs no more than one with a few.

### D5. A building index refuses a retract, and only then

The lookup in D4 needs the inverse index of each consulted reference. While one is building, or has no state row after a restore, the retract or key change is refused with `REFERENCE_INDEX_WARMING`, which says to retry shortly. Only a reference that the writer may read can cause it.

*Alternative:* refuse `enforce` until the index is ready. It limits warming to repairs, but an owner would need two revises for one request. The index of a new reference builds in the background in either case.

### D6. Turning enforcement on checks the stored rows

Revise already reads and validates every stored row in `_prepare_revision`. When `enforce` turns on, or when the target or the mapping of an enforced reference changes, the same pass checks their values with D3's function. A value that does not resolve refuses the revise with `REFERENCE_NOT_FOUND`, the number of rows, and the first 20 values. `validate_revision` uses the same path, so it gives the same answer.

The inverse index cannot answer this. A new reference has no entries yet, and a malformed value never gets one.

Turning `enforce` off never checks the target, so an owner can always relax a reference whose target is gone or withheld.

### D7. The declarations that target a collection are cached

D4 must know which references name a collection. Parsing every manifest on each retract is too slow and fails when one manifest cannot be parsed. The writer caches each manifest's enforced references by manifest hash, as `link_fields` does for links.

## Risks / Trade-offs

- **Work under the write lock.** D3 does one indexed lookup per new value, and D4 one per removed key and reference. Both follow the size of the request. D6 follows the number of stored rows, as the existing validation does.
- **A writer who cannot read the target collection cannot add to an enforced reference.** That follows from D2, and the refusal says that no readable row has the key.
- **An older release refuses a manifest that holds `enforce`.** The effect is vault-wide, as for `key`. The downgrade section in `docs/release.md` covers both.

## Migration Plan

None. No reference is enforced until an owner declares it.
