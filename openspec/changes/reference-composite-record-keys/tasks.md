## 1. Build

- [ ] 1.1 Parse and validate `key` on create, revise and pack preview through one target-shape rule
- [ ] 1.2 Return row-level reference values, and build the key text in one function for forward and inverse resolution
- [ ] 1.3 Carry the values through related, paths, filters, grouping, inverse, SQL `__ref`, warnings, inspect and import reports, and show every part of an unresolved value
- [ ] 1.4 Require every mapped source field and every target key field to be readable
- [ ] 1.5 Reset the inverse index when the mapping changes
- [ ] 1.6 Update the manifest description that agents read, `docs/records.md` and the downgrade section of `docs/release.md`

## 2. Proof

- [ ] 2.1 End to end on a store: link by a two-field key with differing field names, read through it both ways, change the mapping, and show that withheld and missing rows read alike
- [ ] 2.2 On real models: an agent declares a two-field reference from the tool texts alone, and corrects a refused mapping
