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

If the declaring field is empty, the row has no reference, as today. If the declaring field has a value and another mapped field is empty, the reference reads `unresolved`. An empty string counts as no value in every mapped field. SQL's default treats any empty part as "no reference", which would hide a half-filled row. A canonical row ref in the declaring field still names its row by itself, and the other mapped fields are then not read.

### D3. One function builds the matched key

`ReferenceDeclaration.values(row)` returns hashable reference values that carry every part. A canonical row ref is the exception: its value carries only the ref, so two rows with one ref count as one value. `BoundReference` and `reference_index.match` hand them to one shared function that returns the canonical key text, or nothing when a part is missing, as `complete_natural_key` does. Today each builds its own, so the duplicate goes and the two answers cannot drift.

Reports of unresolved values keep `value`, the declaring field's text, and add `key`, an object with the value of each target key field. Otherwise one shelfmark in two libraries would list as two identical entries. `record_governance` validates the inspection reply field by field, so it must admit `key`. Single-field references report as today.

### D4. A changed mapping rebuilds the inverse index

`reference_index.revise` resets a field's index state when the target collection changes. It must also reset when `key` changes. Otherwise the old matches stay marked ready, and inverse reads are wrong.

### D5. Create and revise check the two sides separately

- **Source side, on every create and revise:** each mapped field exists, is top-level and single-valued, and the declaring field is one of them. Removing a mapped field is therefore refused, even when the declaration is unchanged.
- **Target side, when the declaration or the type of a mapped field changes:** the target is admitted, every key field is mapped, and the types match. A target that is later deleted or withheld still never blocks an unrelated revise.

### D6. Every part must be readable

A query through the reference depends on every mapped source field and on every key field of the target. It is refused with `QUERY_FIELD_UNAVAILABLE` when the caller may not read one of them. `inspect` omits the inbound declaration in that case. An inverse expansion that names it is refused with the same code, as for a withheld source field today, because an omission would look like an empty answer.

### D7. Agents can see the mapping

The normalized contract of a collection shows `key` beside the target, so an agent can verify what it declared. The digest that field grants bind includes `key` only when it is declared, so grants on existing collections keep matching.

### D8. A read that cannot follow a link says so, and a plain query names the typed one

A plain filter, sort or column reads the row alone. A path through a reference, such as `loan.lending_library`, needs the typed query. Before this change such a plain query failed after it had started, with the error of a busy store.

The read is refused before it runs. The message names the reference and says that this read takes the row's own fields. The rest depends on the read:

- **A plain query**, in Records or Planning, also gets a typed call that runs as it is shown. The call holds the collection and a page size, and nothing of the request. The message then gives the shapes that the typed query takes: the path in `select`, `where` and `order_by`. For Planning it adds that the typed query reads plans of every lifecycle.
- **A path through a reference with several values** gets the same call. The message says that `related` takes the name of the reference and lists the linked rows, and that the typed query does not filter, sort or select by their fields.
- **A timeline, or the read of one row,** has no typed query that answers the same question. Its message sends the agent to the linked collection.

The agent writes the query. The text fits in 512 bytes, the limit of a Planning refusal. A reference name above 64 bytes is left out of the message, because a cut name reads as a real one.

An earlier version translated the caller's whole query and handed it over. That failed in three ways. Plain and typed queries differ in the order of empty values, in text that starts with a number, and in the size of `in`. Planning and the child-row path rebuild a refusal from its message and drop its structured retry, and a structured retry can only name the tool that was called. A query inside the message is prose, and the reply collapses its white space.

Alternatives:

- Let the plain query follow links. It would give one collection two query engines with different rules for empty values and types. The typed query already does this work.
- Show a call with the caller's path in `where`. With `exists` it drops the rows without a link, and for a path that the typed query does not take it is refused.

## Risks / Trade-offs

- **An older release refuses a manifest that holds `key`.** Several readers parse every manifest, so one such manifest affects page citations, inspection and index seeding across the vault. Before a downgrade below this release, revise the declaration away. `docs/release.md` gets a section that says so.
- **A row can hold two copies of one identifier** when a collection adds a field only to carry a reference. The design does not prevent this.

## Migration Plan

None. Existing declarations parse and behave as before.
