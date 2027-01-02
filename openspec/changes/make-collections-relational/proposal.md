# Proposal

## Why

An agent that records a measured process today ends up with its numbers in prose. For example, a fruit-drying batch has masses in grams, a slice thickness in millimetres and a final weight that is still to come. Nothing can be computed from such a record. The agent has no good alternative:

- The silent create path (`add_record` with `new_collection`, `new_fields`) cannot link a new child collection to its parent. It refuses `references`, and it refuses a field whose first value is still unknown.
- A field's `units` list is metadata that nothing reads. The structured-collections spec promises a "declared unit constraint" that the code does not enforce. A value in kilograms and a value in grams land in one field without conversion.
- Governed SQL computes ratios and yields ad hoc, but no formula can be saved. Every agent writes it again, and two agents can compute "yield" two ways.

The goal is the relational capabilities that an agent needs from SQLite or Postgres, made simple for agents. The table says which ones Records cover after this change:

| Capability | After this change |
|---|---|
| One-to-many | Covered: a reference field on the child, now also declared on the silent create path. |
| Many-to-one | Covered: the same reference, read from the child. |
| One-to-one | Partly covered: a child keyed on its reference field, or on every field that a several-field key maps, holds one row for each stored value. A row ref and a key string can still name one parent twice, until `unique` in `enforce-collection-references`. |
| Many-to-many | Covered by a junction collection with two references, one to each side, or by a many-valued reference when the parent has one key field. No new mechanism. |
| Joins | Covered where governed SQL is on (see Views): it joins a child to its parent. A typed query joins through a reference on its base-row path; a SQL join for it is in `enforce-collection-references`. |
| Views and derived values | Covered where governed SQL is on: a saved SQL view. By default, that is a personal store on Linux with Python 3.12 or later, and a Cloud cell. Elsewhere, Hosted included, it is off until the setting is on. |
| Typed numbers with units | Covered: measurement units and one conversion rule. |
| Reference integrity (`unique`, `on_retract`) | Not covered: `enforce-collection-references`, a planned change that is not merged yet. |
| Triggers, transactions, DDL, write SQL, roles | Out of scope. |

## Decision

Three decisions need a durable spec, because later work on capture, queries and vocabulary must not reopen them:

1. The silent create path may declare a reference to an existing collection that the agent can read. This narrows the "no references" bound of `capture-structured-work-automatically`: that bound kept an agent from inventing structure, but linking to an existing parent is recognition, not invention.
2. A measurement unit is vocabulary, not code. Units live in a `measurement-units` registry with a quantity, a factor and an offset as data. A number field declares one canonical unit. A write of a row through `add_record`, `edit_record`, or an append or update in `change_records` converts to it with one rounding rule. An import and a bulk upsert convert nothing and take bare numbers in the declared unit.
3. A formula has one home: a saved SQL view on the collection that it reports on. It runs through governed SQL under the caller's own admission, so a view never grants a row or a field.

## What Changes

- **Silent-path references.** `add_record` `new_collection` takes `references: {<field>: <collection title or ref>}`, and `new_fields` takes `options.references`. For a parent whose natural key has several fields, a target is `{collection, key}` instead. The field that declares the reference does not count toward the field cap of an automatic collection, which rises from 12 to 24 content fields; other mapped fields count.
- **Measurement units.** A new `measurement-units` registry ships in the core vocabulary pack, and a vault can add units. A number or integer field declares `unit`. A write of a row takes a bare number in that unit, or `{value, unit}` in any unit of the same quantity, and converts it. An import and a bulk upsert take only bare numbers in that unit. A wrong quantity or an unknown unit is refused with the fix. Replies carry a `units` map. The first value `{value, unit}` types a new field on the silent path, also when the value is null.
- **Saved SQL views.** `manage_memory` `records.save_view` saves a governed SQL statement as `views.<name>` on a collection. Other statements read it as the relation `<view>@<collection>`, and `query_records options.view` runs it.
- **`@` is reserved in SQL relation names.** A relation name with `@` names a saved view, so a collection title that contains `@` no longer names a SQL relation. Migration: no stored data changes, and no saved statement exists before this change. A statement that named such a collection by its title is refused with `QUERY_SQL_INVALID`; it names the collection by its `ref:` alias instead.
- **Recall serves views and units.** When recall serves a collection's rows, it also serves up to five saved views whose statement the caller is shown, with the call that runs each, and the unit of each value. A later session then runs the view rather than computing its formula again. Recall places every collection's rows first, so a view only takes room the rows left.
- **Spec drift.** The legacy `units` list is stated as descriptive metadata, and the unit constraint moves to `unit`.

## Capabilities

### New Capabilities
- `saved-sql-views`: saved governed SQL statements, their naming, governance and dependency tracking.

### Modified Capabilities
- `structured-collections`: measurement units on number fields.
- `records`: silent-path references and unit-typed first values.
- `collection-row-references`: the refusal of a link without its whole key proposes one, and a target that no link can match is refused as that first.
- `governed-sql-queries`: a title that contains `@` names no relation.
- `context-activation`: recall serves the saved views and units of the rows it serves.

## Impact

- Code: `automatic_collection.py`, `record_memory.py`, `public_tools.py`, `structured_collections.py`, `records.py`, `measurement_units.py`, `query_engine/governed_sql.py` and its SQL helpers, `collection_store/writer.py`, `collection_store/unit_declarations.py`, `collection_store/reference_declarations.py`, `collection_store/typed_storage.py`, `record_governance.py`, the vocabulary registry and a new pack file.
- Recall: `records_digest.py`, `records_rows.py`, `subject_records.py` and the retrieve hook `_hooks/evermatter_retrieve_nudge.py` serve the saved views and units beside the rows.
- Tool schema: `add_record` `new_collection` gains `references`. `tool_surface_contract.json` and the ChatGPT schema change.
- Delivery: two pull requests. The second adds links to a parent whose natural key has several fields. Reference integrity and the SQL join for typed paths moved to `enforce-collection-references`, which waits on open changes to the retract path and the store writer.
- Cloud and Hosted: saved SQL views follow the governed SQL setting, which is on by default in a Cloud cell and off in a Hosted cell.
- Ordering: this change archives after `capture-structured-work-automatically`, whose `records` requirements it modifies.
