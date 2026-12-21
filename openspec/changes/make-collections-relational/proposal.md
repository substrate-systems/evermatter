# Proposal

## Why

An agent that records a measured process today ends up with its numbers in prose. For example, a fruit-drying batch has masses in grams, a slice thickness in millimetres and a final weight that is still to come. Nothing can be computed from such a record. The agent has no good alternative:

- The silent create path (`add_record` with `new_collection`, `new_fields`) cannot link a new child collection to its parent. It refuses `references`, and it refuses a field whose first value is still unknown.
- A field's `units` list is metadata that nothing reads. The structured-collections spec promises a "declared unit constraint" that the code does not enforce. A value in kilograms and a value in grams land in one field without conversion.
- Governed SQL computes ratios and yields ad hoc, but no formula can be saved. Every agent writes it again, and two agents can compute "yield" two ways.
- A reference is always soft. One-to-one and "do not retract a row that others depend on" cannot be declared.

The goal is the operations and capabilities of SQLite and Postgres, made simple for agents: typed numbers with units, row-to-row relations with integrity, derived values and aggregation, and collections that the agent creates and evolves without the user designing them. It is not DDL, write SQL, triggers or roles.

## Decision

Four decisions need a durable spec, because later work on capture, queries and vocabulary must not reopen them:

1. The silent create path may declare a reference to an existing collection that the agent can read. This narrows the "no references" bound of `capture-structured-work-automatically`: that bound kept an agent from inventing structure, but linking to an existing parent is recognition, not invention.
2. A measurement unit is vocabulary, not code. Units live in a `measurement-units` registry with a quantity, a factor and an offset as data. A number field declares one canonical unit, and every write converts to it with one rounding rule.
3. A formula has one home: a saved SQL view on the collection that it reports on. It runs through governed SQL under the caller's own admission, so a view never grants a row or a field.
4. Reference integrity is opt-in per reference: `unique` for one-to-one, and `on_retract: refuse` to protect a row that others depend on. The default stays a warning.

## What Changes

- **Silent-path references.** `add_record` `new_collection` takes `references: {<field>: <collection title or ref>}`, and `new_fields` takes `options.references`. A reference field does not count toward the field cap of an automatic collection, which rises from 12 to 24 content fields.
- **Measurement units.** A new `measurement-units` registry ships in the core vocabulary pack, and a vault can add units. A number or integer field declares `unit`. A write takes a bare number in that unit, or `{value, unit}` in any unit of the same quantity, and converts it. A wrong quantity or an unknown unit is refused with the fix. Replies carry a `units` map. The first value `{value, unit}` types a new field on the silent path, also when the value is null.
- **Saved SQL views.** `manage_memory` `records.save_view` saves a governed SQL statement as `views.<name>` on a collection. Other statements read it as the relation `<view>@<collection>`, and `query_records options.view` runs it.
- **Integrity options.** `references` takes `unique: true` and `on_retract: "refuse"`.
- **Spec drift.** The legacy `units` list is stated as descriptive metadata, and the unit constraint moves to `unit`.

## Capabilities

### New Capabilities
- `saved-sql-views`: saved governed SQL statements, their naming, governance and dependency tracking.

### Modified Capabilities
- `structured-collections`: measurement units on number fields.
- `records`: silent-path references and unit-typed first values.
- `collection-row-references`: `unique` and `on_retract` options.

## Impact

- Code: `automatic_collection.py`, `record_memory.py`, `public_tools.py`, `structured_collections.py`, `records.py`, `query_engine/governed_sql.py` and its SQL helpers, `collection_store/writer.py`, `record_governance.py`, the vocabulary registry and a new pack file.
- Tool schema: `add_record` `new_collection` gains `references`. `tool_surface_contract.json` and the ChatGPT schema change.
- Delivery: two pull requests. The first carries the silent-path references, units and saved views. The second carries the integrity options. It waits on two open pull requests that edit the retract path and the store writer.
- Cloud and Hosted: saved SQL views follow the governed SQL setting, which is off there by default.
- Ordering: this change archives after `capture-structured-work-automatically`, whose `records` requirements it modifies.
