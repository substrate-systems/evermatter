# Tasks

## 1. Silent-path references

- [x] 1.1 Red: `add_record` `new_collection.references` creates a child linked to a readable store parent; a withheld and a missing target refuse alike; a reference field does not count toward `MAX_FIELDS`; `options.references` with `new_fields` adds a linked field.
- [x] 1.2 Implement in `automatic_collection.py` and `record_memory.py`; extend `NewCollection` in `public_tools.py`; regenerate `tool_surface_contract.json`.
- [x] 1.3 Red, then implement: a silent create and `new_fields` link to a parent whose natural key has several fields, and a target named without its whole key is refused with a proposed key to check, also before a person is asked to confirm the create.
- [x] 1.4 Red, then implement: `records.describe` takes a `collection` and answers as `records.inspect`, whose reply shows the natural key, the fields and the link value.

## 2. Measurement units

- [x] 2.1 Add the `measurement-units` registry: pack file, registry spec, unique symbols and spellings, no name that folds onto a symbol, country-keyed measures, immutable attributes, overlay additions.
- [x] 2.2 Red: conversion and the one rounding rule (kg to g, lb to g, °F to °C, decimal-string source), wrong quantity, unknown and ambiguous unit, integer fraction, receipt text, bare number unchanged.
- [x] 2.3 Implement `unit` parsing, write conversion, the `units` reply map (rows, aggregates, SQL results), describe and SQL describe, and the revise rules.
- [x] 2.4 Silent path: `{value, unit}` and `{value: null, unit}` type a new field.

## 3. Saved SQL views

- [x] 3.1 Red: save, title refusal with `ref:` repair, read set, relation naming, nesting and cycle, withheld part reads as absent, no cache across a revise, stale read set, revise refusal, SQL off.
- [x] 3.2 Implement `records.save_view` (within the 32-view limit), view resolution in governed SQL discovery, the `options.view` route and manifest-load validation.
- [x] 3.3 Project SQL views in inspect, describe and manifest page reads: `sql` and `reads` only for a caller from whom nothing in the vault is withheld, or who reads the host and every collection in `reads` whole.
- [x] 3.4 Serve up to five saved views whose statement the caller is shown, each with its call, and the unit of each value wherever recall serves Records rows: the `records` block, the `subject_records` ledger and the hook's lines. Place every entry's rows first, with the count of its views; views take only the room left, so a view never costs a row.

## 4. Acceptance on real models

- [x] 4.1 Add invented-domain cases to `benchmarks/membench/outcome/incidents/cases/relational-collections.json`: a linked child with unit-typed fields and a correction into another quantity, and a calculation saved as a SQL view that a fresh session reads on a new row; admit each case with a real-model run.
- [x] 4.2 Run it on the hookless Claude Code actor at one draw, then three draws for the hand-over; record each run in the eval-runs collection.

## 5. Delivery

- [x] 5.1 Update the scaffold skill reference and the tool descriptions; add a user note.
- [ ] 5.2 Run the scoped suites, the strict OpenSpec gate, the privacy gate and the derived-artifact regeneration; open the PR; independent review; merge.

## 6. Release and closure

- [ ] 6.1 Release through the ordinary path and refresh the ChatGPT schema; on the installed service, check `unit`, a conversion and a saved view in a scratch vault.
  - 2027-01-01, release 0.267.0 installed, scratch vault: a declared unit is served with its values, a write in another unit is converted and named in the receipt, a volume is refused for a mass field, and a saved view runs by name and is offered by recall once the indexes hold it. Open: the ChatGPT schema refresh.
- [ ] 6.2 Archive after `capture-structured-work-automatically` archives.
