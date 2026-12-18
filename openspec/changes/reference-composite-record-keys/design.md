## Context

`collection-row-references` ships single-field references. Two facts in the code shape this change.

- A row's natural key, whatever its number of fields, is already stored as one canonical text in `items.natural_key`. `manifest_natural_key` builds it, and a unique index on `(collection_id, natural_key)` covers it.
- Forward resolution (`BoundReference._lookup`) and the inverse index (`reference_index.match`) each build that text from one value, through a one-field dictionary. The inverse read compares `item_references.match` with `items.natural_key`.

So a composite reference needs a wider input, not new storage.

## Goals / Non-Goals

**Goals**

- Link to a collection that is identified by several fields, using values that the source row already holds.
- Reveal nothing new about withheld rows or fields.

**Non-Goals**

- Refusing a write for an unresolved reference. A later change owns that.
- One field that refers to different collections, depending on another field.
- A composite reference from an array, or from a property of objects in an array.
- Composite references for `link` fields, which name pages.

## Decisions

### D1. `key` maps every key field of the target to a field of the row

The declaration sits on one of the mapped source fields, and that field's path stays the name of the reference. `related`, dotted paths, saved views and the index state need no new naming. The mapping lists every key field, so nothing is inferred from matching names.

A target with a single-field key keeps the short form, and `key` is refused there. There is one way to write each reference.

*Alternative:* map only the remaining parts and let the declaring field supply the last one. It is shorter, but the system cannot say which part is missing when the field names differ. *Alternative:* a manifest-level list of named relations. It is more general, but it adds a second way to declare a reference. Rejected until one field needs two references.

### D2. A missing part makes the reference unresolved

If the declaring field is empty, the row has no reference, as today. If the declaring field has a value and another mapped field is empty, the reference reads `unresolved`. SQL's default treats any empty part as "no reference", which would hide a half-filled row. A canonical row ref in the declaring field still names its row by itself, and the other mapped fields are then not read.

### D3. One function builds the matched key

`ReferenceDeclaration.values(row)` returns hashable reference values that carry every part. `BoundReference` and `reference_index.match` hand them to one shared function that returns the canonical key text. Today each builds its own, so the duplicate goes and the two answers cannot drift.

Reports of unresolved values show every part. Otherwise one shelfmark in two libraries would list as two identical entries.

### D4. A changed mapping rebuilds the inverse index

`reference_index.revise` resets a field's index state when the target collection changes. It must also reset when `key` changes. Otherwise the old matches stay marked ready, and inverse reads are wrong.

### D5. Every part must be readable

A query through the reference depends on every mapped source field and on every key field of the target. It is refused with `QUERY_FIELD_UNAVAILABLE` when the caller may not read one of them. `inspect` and the inverse expansion omit the declaration in that case, as they do for a withheld source field.

## Risks / Trade-offs

- **An older release refuses a manifest that holds `key`.** Several readers parse every manifest, so one such manifest affects page citations, inspection and index seeding across the vault. Before a downgrade below this release, revise the declaration away. `docs/release.md` gets a section that says so.
- **A row can hold two copies of one identifier** when a collection adds a field only to carry a reference. The design does not prevent this.

## Migration Plan

None. Existing declarations parse and behave as before.
