## Context

References resolve at read time. After a commit, the writer opens a read session and reports values that do not resolve. The inverse index holds, for each source row, the key text or row ref that each reference names. Retract is the only operation that takes a row out of current state. An update can change a row's natural key when the row has an explicit item key.

## Goals / Non-Goals

**Goals**

- An owner can ask that the new values of one reference name a stored row.
- Validation and preview refuse what commit refuses, with the same code.

**Non-Goals**

- Enforcement for writers with restricted access (D2).
- Cascading retracts or updates, setting a reference to empty, and renaming a key together with the rows that name it.
- Enforcement for `link` fields, which name pages.
- SQLite foreign keys. They cannot express a natural key held as text.

## Decisions

### D1. Enforcement is a flag on the reference

`references: {collection: <ref>, enforce: true}`. The default is absent, and `false` means the same as absent. It is a property of the reference, not of the collection, because one row can hold a strict reference and a loose one.

### D2. Enforcement binds a writer from whom nothing is withheld

`egress.caller_restricted` answers whether anything could be withheld from a caller. When it says no, the writer is bound: the check may read every stored key, and a refusal may name any row.

When it says yes, nothing in this change applies to the writer. The write commits and warns as today, the retract passes as today, and an import reports as today. Such a writer can therefore leave an enforced reference unresolved, and the collection's inspection shows it to the owner.

*Alternative:* enforce for restricted writers too. Each refusal must then hide withheld rows, wait for rows whose classes are not proven, and limit the number of release decisions. These rules conflict with each other, and the result still does not guarantee that the reference holds. *Alternative:* refuse every write of a restricted writer to such a collection. It would stop that writer from saving at all because an owner wanted a check.

### D3. Only a value that the write adds is checked

For each reference, the check takes the values that the row holds after the write, minus those that it held before. A composite value is the whole set of its parts. An insert and a revival hold nothing before. So an edit of another field, a new element in an array, or a changed property beside a reference is never refused because an older value lost its target. The check runs after an update has been placed in time, so a correction that changes only a field's history is not checked. A request that replays a committed one answers as it does today.

A value that names no stored row is refused with `REFERENCE_NOT_FOUND`. The refusal names the reference and the value.

### D4. One check, asked twice with the same inputs

One function answers which values name no row. It looks up keys in the stored items of the target collection, on the writer's own connection. It makes no release decision. A key that the request adds counts as present, and a key that it removes counts as absent.

- **While the candidate is prepared.** Append, update, triage and bulk planning call it, so validation and preview give the commit's answer, and bulk can reject single rows.
- **In the write transaction, before its row writes.** The write lock is held, so the answer cannot change any more. This is the authority, and it catches a target that left after preparation.

A single write that fails the second check is refused with `REFERENCE_NOT_FOUND`. A bulk write is refused as a moved basis, which plans it again and then rejects the row. An import plans its batch again instead of failing the job.

### D5. Bulk writes and imports reject rows

A row with an unresolved value is an ordinary rejected row, and `on_reject` decides as for any other rejection. In `bulk_upsert`, a target may stand anywhere in the request. Planning records which added keys each row relies on. At the end of `acquire`, which can still reject rows, a row is rejected too when a key it relies on is not stored and its only source in the request was rejected. This runs in memory and repeats until nothing changes.

In an import, a target must be stored or stand on an earlier row of the file. Batches close by rows, bytes and read time, so a rule that looked at the batch would depend on the speed of the machine. "Earlier" counts every row of the file, also one that a later row with the same key supersedes. An import keeps the last of several rows with one key. A row that enforcement rejects supersedes nothing, so the check runs before that collapse, and the earlier good row stays. Bulk planning reuses that answer.

Preview applies the same rules and counts these rows in `would_reject`, within its existing time budget and coverage report.

### D6. A row that is still named cannot leave

After the row writes of a transaction, the writer looks up each key that the transaction removed: the natural key and the row ref of a retracted row, or the old natural key of a re-keyed one. Row refs survive a key change, because the item key stays. When an enforced reference still names such a key, the transaction is refused with `RECORD_STILL_REFERENCED`. A row that names only itself can be retracted, because its own index entries are gone by then.

The refusal lists up to 20 referring rows by collection and item key, and says that there are more when a 21st exists. The lookup stops there.

The refusal names the ways out. For a retract: point the referring rows at another row, empty or retract them, or turn `enforce` off. For a rename: hold the reference as a row ref, empty the referring fields first, or turn `enforce` off for the rename. No single write moves a parent and its children, and bulk rows carry no item key, so a key that enforced values name cannot be renamed directly.

While the inverse index of such a reference builds, or has no state row after a restore, the retract or key change is refused with `REFERENCE_INDEX_WARMING`. The refusal names the reference and the share of rows that is built, because a large collection can take much longer than a retry.

### D7. Turning enforcement on checks the stored rows

Revise already reads and validates every stored row in `_prepare_revision`. When `enforce` turns on, or when the target or the mapping of an enforced reference changes, the same pass checks their values with D4's function. A value that does not resolve refuses the revise with `REFERENCE_NOT_FOUND`, the number of rows, and the first 20 values. `validate_revision` uses the same path, so it gives the same answer. The inverse index cannot answer this: a new reference has no entries yet, and a malformed value never gets one.

A restricted author cannot do this check, so either change is refused with `ENFORCE_NEEDS_FULL_ACCESS`. The refusal depends only on the author and the manifest text.

Turning `enforce` off never checks the target, so any author who may revise the collection can relax a reference whose target is gone. The comparison in `require_targets` therefore ignores `enforce`.

### D8. The enforced references to a collection are cached

D6 must know which references name a collection. The writer caches each manifest's enforced references by manifest hash, as `link_fields` does for links, so a retract does not parse every manifest. Unlike `link_fields`, it skips a manifest that does not parse, because one broken manifest must not stop every retract in the vault.

## Risks / Trade-offs

- **An enforced reference can still end up unresolved** through a restricted writer (D2). Reads and inspection report it, as for any other reference.
- **Work under the write lock.** D4 does one indexed lookup per distinct added value, once in preparation and once under the lock. D6 does one per removed key and reference. Both follow the size of the request. D7 adds up to one lookup per distinct stored value to a pass that already reads every row.
- **An older release refuses a manifest that holds `enforce`.** The effect is vault-wide, as for `key`. The downgrade section in `docs/release.md` covers both.

## Migration Plan

None. No reference is enforced until an owner declares it.
