## 1. Record

- [x] 1.1 Add `skills_generation` and `skills_turn_refs` to `served_context` by migration, write them in `append`, and decode them in `read()`.
- [x] 1.2 Pin the skill references of listed and named candidates in `compile_block`, add `catalogue_offers`, and fill it once per generation from that pin in `finalize`.
- [x] 1.3 Delete `catalogue_offers` rows that no retained row names in `sweep`.

## 2. Report

- [x] 2.1 Resolve every reference of the report in one batch through the three steps of `resolve_identifier_read_only`, replacing the per-reference lookup.
- [x] 2.2 Add the `catalogue` section with `offered`, `opened`, `offers_open`, `offers_uncovered` and `offers_unrecorded`, each read counted once, and its own cap flag.
- [x] 2.3 Add `linked_opened` for every counted read, from `skill_block.linked`, and drop skill pages from `_destinations`.
- [x] 2.4 Add the catalogue meaning with every limit the spec names.

## 3. Prove

- [x] 3.1 Unit tests for the scenarios of the spec delta and for a row from before the migration.
- [x] 3.2 Measure the `working_set.served_context` span before and after on a generated catalogue at the shipped bounds.
- [x] 3.3 Measure the report and its resolution query count on 2000 rows over a production-sized generated vault, before and after.
- [x] 3.4 Release, then confirm on the installed release that a read of a catalogue skill shows in the catalogue section. Done on the installed v0.218.0 release: a served catalogue offered a skill, the read of that skill was logged, and the report's catalogue section counted the skill as offered and opened, each observed once.
