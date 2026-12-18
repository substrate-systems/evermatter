## Context

References resolve at read time. After a commit, the writer opens a read session and reports values that do not resolve. The inverse index holds, for each source row, the key text or row ref that each reference names. Retract is the only operation that takes a row out of current state. An update can change a row's natural key when the row has an explicit item key.

## Goals / Non-Goals

**Goals**

- An owner can ask that new values of one reference name a row.
- Validation and preview refuse what commit refuses, with the same code.
- A refusal reveals nothing about a collection, field or row that the writer cannot read.

**Non-Goals**

- A guarantee that every enforced value always resolves. A writer who cannot read the referring collection can still retract a target (D5).
- Cascading retracts or updates, setting a reference to empty, and renaming a key together with the rows that name it.
- Enforcement for `link` fields, which name pages.
- SQLite foreign keys. They cannot express a natural key held as text, a release decision, or a target in the same table.

## Decisions

### D1. Enforcement is a flag on the reference

`references: {collection: <ref>, enforce: true}`. The default is absent, and `false` means the same as absent. It is a property of the reference, not of the collection, because one row can hold a strict reference and a loose one.

### D2. Only a value that the write adds is checked

For each reference, the check takes the values that the row holds after the write, minus those that it held before. A composite value is the whole set of its parts. An insert and a revival hold nothing before. So an edit of another field, a new element in an array, or a changed property beside a reference is never refused because an older value lost its target. A correction that changes only a field's history is not checked, because it leaves the current value alone. The check therefore runs after the update has been placed in time. A request that replays a committed one answers as it does today.

A value that names no row the writer may read is refused with `REFERENCE_NOT_FOUND`. The refusal names the reference and the value that the caller sent.

The writer must be able to read the target collection and every field of its natural key. Otherwise every value is refused with the same code and text. Without that rule, commit against refusal would tell a writer whether a withheld key exists. A withheld row and a missing one read the same.

### D3. One check, asked twice with the same inputs

One function answers which values name no row. It reads on the writer's own connection and decides releases as a read, because the writer only reads the target. Its inputs are the stored rows, the keys that the request adds, and the keys that the request removes. A key that the request adds counts as present without a release decision: its classes are not proven until the end of the transaction, and the writer sent it. A key that the request removes counts as absent.

- **While the candidate is prepared.** Append, update, triage and bulk planning call it, so validation and preview give the commit's answer, and bulk can reject single rows.
- **In the write transaction, before its row writes.** The write lock is held, so the answer cannot change any more. This is the authority, and it catches a target that left after preparation.

A single write that fails the second check is refused with `REFERENCE_NOT_FOUND`. A bulk write is refused as a moved basis, which plans it again and then rejects the row. An import plans its batch again instead of failing the job.

**Rows that wait for their proof.** A row's classes may still wait for their proof, for example just after another writer saved it. To a writer whose access depends on classes, such a row reads as withheld. That state is short, so it never gives a final answer. This rule comes before every `REFERENCE_NOT_FOUND` in this design, for writes, bulk writes, imports and revises:

- While any row of a readable target collection waits, a value that does not resolve gets the retry answer of `RowsUnproven`, which a write to such a collection already gives. It gets that answer whether it names a waiting row or no row, so the answer reveals no key.
- An import leaves the batch for a later tick, as `_LineagePending` does today. It does not pause the job.
- A row whose classes are unknown, not waiting, reads as withheld. No later tick changes it, so a retry would never end.

### D4. Bulk writes and imports reject rows

A row with an unresolved value is an ordinary rejected row, and `on_reject` decides as for any other rejection. In `bulk_upsert`, a target may stand anywhere in the request. Planning records which added keys each row relies on. At the end of `acquire`, which can still reject rows, a row is rejected too when a key it relies on is not stored and its only source in the request was rejected. This runs in memory and repeats until nothing changes.

In an import, a target must be stored or stand on an earlier row of the file. Batches close by rows, bytes and read time, so a rule that looked at the batch would depend on the speed of the machine. "Earlier" counts every row of the file, also one that a later row with the same key supersedes. An import keeps the last of several rows with one key. A row that enforcement rejects supersedes nothing, so the enforcement check runs before that collapse, and the earlier good row stays. Preview applies the same rule and counts these rows in `would_reject`, within its existing time budget and coverage report.

### D5. A row that is still named cannot leave

After the row writes of a transaction, the writer looks up each key that the transaction removed: the natural key and the row ref of a retracted row, or the old natural key of a re-keyed one. Row refs survive a key change, because the item key stays. When an enforced reference still names such a key, the transaction is refused with `RECORD_STILL_REFERENCED`. A row that names only itself can be retracted, because its own index entries are gone by then.

A key that enforced values name can therefore not be renamed directly. No single write moves a parent and its children, and bulk rows carry no item key. The refusal of a rename names the ways out: hold the reference as a row ref, empty the referring fields first, or turn `enforce` off for the rename. The refusal of a retract names its own: point the referring rows at another row, empty or retract them, or turn `enforce` off.

Only references that the writer may read in full are consulted: the collection, the declaring field and every mapped field. A referring row that the writer may not read does not block and is not mentioned. The retract then succeeds, and the hidden row reads `unresolved`. Refusing instead would reveal that the row exists, and the writer could not act on the refusal. While any row of a consulted referring collection waits for its proof (D3), the retract or key change gets the retry answer, whether or not a waiting row names the key.

The lookup streams referring rows and stops at the 21st readable one. The refusal lists 20 by collection and item key, and says that there are more when a 21st exists. When releases differ by row, the lookup stops after 1,000 release decisions. A list that is then not empty refuses. An empty one lets the write pass, because a refusal would reveal hidden rows. A collection with one release for all rows needs no decision per row, so no limit applies to it.

### D6. A building index refuses a retract, and only then

The lookup in D5 needs the inverse index of each consulted reference. While one is building, or has no state row after a restore, the retract or key change is refused with `REFERENCE_INDEX_WARMING`. The refusal names the reference and the share of rows that is built, because a large collection can take much longer than a retry. Only a reference that the writer may read can cause it.

*Alternative:* refuse `enforce` until the index is ready. It limits warming to repairs, but an owner would need two revises for one request. The index of a new reference builds in the background in either case.

### D7. Turning enforcement on checks the stored rows

Revise already reads and validates every stored row in `_prepare_revision`. When `enforce` turns on, or when the target or the mapping of an enforced reference changes, the same pass checks their values with D3's function. A value that does not resolve refuses the revise with `REFERENCE_NOT_FOUND`, the number of rows, and the first 20 values. While the target has waiting rows, it gets the retry answer of D3 instead. `validate_revision` uses the same path, so it gives the same answer.

The inverse index cannot answer this. A new reference has no entries yet, and a malformed value never gets one.

Turning `enforce` off never checks the target, so an owner can always relax a reference whose target is gone or withheld. The comparison in `require_targets` therefore ignores `enforce`.

### D8. The enforced references to a collection are cached

D5 must know which references name a collection. The writer caches each manifest's enforced references by manifest hash, as `link_fields` does for links, so a retract does not parse every manifest. Unlike `link_fields`, it skips a manifest that does not parse. No read serves such a collection, so its rows count as rows that the writer cannot read.

## Risks / Trade-offs

- **Work under the write lock.** D3 does one indexed lookup per distinct added value, once in preparation and once under the lock, and D5 one per removed key and reference. Both follow the size of the request. Targets and referring collections are admitted without visiting their rows. D7 adds up to one lookup per distinct stored value to a pass that already reads every row.
- **An enforced reference can still end up unresolved.** A writer who cannot read the referring rows can retract their target. So can a writer whose readable referring rows stand behind 1,000 hidden ones (D5). The reference then reads `unresolved`, as any other does.
- **A writer who cannot read the target cannot add to an enforced reference.** That follows from D2. The refusal says that no readable row has the key.
- **An older release refuses a manifest that holds `enforce`.** The effect is vault-wide, as for `key`. The downgrade section in `docs/release.md` covers both.

## Migration Plan

None. No reference is enforced until an owner declares it.
