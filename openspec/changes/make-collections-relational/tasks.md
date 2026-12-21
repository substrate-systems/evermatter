# Tasks

## 1. Silent-path references (PR A)

- [x] 1.1 Red: `add_record` `new_collection.references` creates a child linked to a readable store parent; a withheld and a missing target refuse alike; a reference field does not count toward `MAX_FIELDS`; `options.references` with `new_fields` adds a linked field.
- [x] 1.2 Implement in `automatic_collection.py` and `record_memory.py`; extend `NewCollection` in `public_tools.py`; regenerate `tool_surface_contract.json`.

## 2. Measurement units (PR A)

- [x] 2.1 Add the `measurement-units` registry: pack file, registry spec, unique symbols and spellings, no name that folds onto a symbol, country-keyed measures, immutable attributes, overlay additions.
- [x] 2.2 Red: conversion and the one rounding rule (kg to g, lb to g, °F to °C, decimal-string source), wrong quantity, unknown and ambiguous unit, integer fraction, receipt text, bare number unchanged.
- [x] 2.3 Implement `unit` parsing, write conversion, the `units` reply map (rows, aggregates, SQL results), describe and SQL describe, and the revise rules.
- [x] 2.4 Silent path: `{value, unit}` and `{value: null, unit}` type a new field.

## 3. Saved SQL views (PR A)

- [x] 3.1 Red: save, title refusal with `ref:` repair, read set, relation naming, nesting and cycle, withheld part reads as absent, no cache across a revise, stale read set, revise refusal, SQL off.
- [x] 3.2 Implement `records.save_view` (within the 32-view limit), view resolution in governed SQL discovery, the `options.view` route and manifest-load validation.
- [x] 3.3 Project SQL views in inspect and describe: `sql` and `reads` only for a caller for whom the view compiles.

## 4. Acceptance on real models (PR A)

- [ ] 4.1 Add invented-domain cases to `benchmarks/membench/outcome/incidents/cases/relational-collections.json`: a linked child with unit-typed fields and a correction into another quantity, and a calculation saved as a SQL view that a fresh session reads on a new row; admit each case with a real-model run.
- [ ] 4.2 Run it on the hookless Claude Code actor at one draw, then three draws for the hand-over; record each run in the eval-runs collection.

## 5. Delivery of PR A

- [x] 5.1 Update the scaffold skill reference and the tool descriptions; add a user note.
- [ ] 5.2 Run the scoped suites, the strict OpenSpec gate, the privacy gate and the derived-artifact regeneration; open the PR; independent review; merge.

## 6. Reference integrity (PR B, after the retract path and store writer changes in flight merge)

- [ ] 6.1 Red: `unique` (normalised value, unresolved value, hidden row, warming index, revise over duplicates) and `on_retract` (authority, retract and natural-key update refused, unreadable referrers unnamed).
- [ ] 6.2 Implement in `structured_collections.py`, `collection_store/writer.py` and `record_governance.py`.
- [ ] 6.3 Red, then implement: a typed filter, select or order through a declared reference runs as one SQL join under the caller's view (Kleene NULLs for an unresolved hop, `combined` from one aggregate, keyset continuation), analytics row pages on the join path, and a QUERY_TIMEOUT or analytics-select refusal that names the route that works; measure a 4,071 × 3,645 synthetic vault before and after.
- [ ] 6.4 Scoped suites, gates, PR, independent review, merge.

## 7. Release and closure

- [ ] 7.1 Release through the ordinary path and refresh the ChatGPT schema; on the installed service, check `unit`, a conversion and a saved view in a scratch vault.
- [ ] 7.2 Archive after `capture-structured-work-automatically` archives.
