## Context

`collection-row-references` ships single-field references. Three facts in the code shape this change.

- A row's natural key, whatever its number of fields, is already stored as one canonical text in `items.natural_key`. `manifest_natural_key` builds it, and a unique index on `(collection_id, natural_key)` covers it.
- Forward resolution (`BoundReference._lookup`) and the inverse index (`reference_index.match`) both build that same text from one value, through a one-field dictionary. The inverse read compares `item_references.match` with `items.natural_key`.
- The "does not resolve" warning runs after commit, in a separate read session. It cannot refuse anything.

So a composite reference needs a wider input, not new storage. Enforcement needs a new check inside the write transaction.

## Goals / Non-Goals

**Goals**

- Link to a collection that is identified by several fields, using values the source row already holds.
- Let an owner choose, per declaration, that a link always holds.
- Keep the shipped default, and reveal nothing new about withheld rows.

**Non-Goals**

- Cascading deletes or key changes.
- One field that refers to different collections depending on another field.
- `with` on an array, or on a property of objects in an array.
- Composite references for `link` fields, which name pages.

## Decisions

### D1. The declaring field carries one key part, and `with` names siblings for the rest

`with` maps each remaining key field of the target to a top-level, single-valued field of the source row. The reference keeps the declaring field's path as its name, so `related`, dotted paths, saved views and the index state need no new naming. Create and revise refuse a `with` that misses a key part, names an unknown field or an array, or pairs fields of different types.

*Alternative:* a manifest-level list of named relations, as a database declares foreign keys. It is more general, but it adds a second way to declare the same thing and a second namespace for paths. Rejected until a field needs two references.

### D2. A missing part makes the reference unresolved

If the declaring field is empty, the row has no reference, as today. If the declaring field has a value and a sibling is empty, the reference reads `unresolved`. SQL's default treats any empty part as "no reference", which would hide a half-filled row. A canonical row ref in the declaring field still names its row by itself, and the siblings are then not read.

### D3. One function turns a row into reference values

`ReferenceDeclaration.values(row)` returns hashable reference values: the text, and the sibling parts when `with` is declared. `BoundReference` and `reference_index.match` both hand the parts to one shared function that returns the canonical key text. Today the two build it separately. The duplicate goes, so the forward and inverse answers cannot drift.

A query through a composite reference reads the sibling fields. It is refused with `QUERY_FIELD_UNAVAILABLE` when the caller may not read one of them, or any key field of the target.

### D4. `enforce: true` is a deferred check inside the write transaction

After a transaction's rows are written and before it commits, the writer resolves the enforced values of the rows it wrote, on its own connection. A batch may therefore hold a row and its target together. Only rows that the transaction wrote are checked, through the unique key index, so the cost follows the size of the write.

A value resolves only to a row that the writer may read. A withheld target and a missing one give the same refusal, `REFERENCE_NOT_FOUND`, which names the field, the value and the two ways forward: save the target first, or correct the value.

*Alternative:* SQLite foreign keys. Rows of every collection live in one `items` table and declarations live in manifests, so a physical foreign key would need one table per collection. Rejected.

### D5. Retract and key change are refused while an enforced reference names the row

The writer looks the row up in the inverse index, in the same transaction, for enforced declarations only. It refuses with `RECORD_STILL_REFERENCED`, and names the referring collection, the count and a bounded list of rows.

- **Referring rows that the writer cannot read** do not block and are not mentioned. A refusal would reveal them. Their reference then reads `unresolved` to its own readers. The spec states this limit.
- **An index that is still building** cannot prove that nothing refers to the row. The write is refused with `REFERENCE_INDEX_WARMING` and a retry hint. The index builds in the background, so this state ends by itself. It exists only for a collection that an enforced declaration targets.

### D6. Turning enforcement on checks what is stored

A revise that adds `enforce: true` is refused while any stored value does not resolve under the author's view. The refusal carries the distinct count and a bounded list. The check is one join of the inverse index with the key index, on a read snapshot before the write lock. The commit then requires that neither collection changed since that snapshot.

### D7. Imports

Import preview resolves enforced values against the store and the earlier rows of the same file, and refuses to start while any does not resolve. Each batch then passes the D4 check. A batch that fails it, because a target was retracted meanwhile, stops the import with the committed batches kept and the failing rows named.

## Risks / Trade-offs

- **An owner turns enforcement on and then cannot save a quick note.** The default is off, the refusal names both ways forward, and a revise turns it off.
- **An older release reads a manifest with `with` or `enforce`.** It refuses the unknown key, as for any newer declaration. Before a rollback below this release, revise the declaration away.
- **The inverse index becomes a correctness input for enforced targets.** Today a gap in it only delays a count. The index rebuild test compares it with an independent computation, and gains composite rows.

## Migration Plan

None. Existing declarations parse and behave as before.
