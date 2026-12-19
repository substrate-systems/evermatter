## 1. Build

- [x] 1.1 Parse `key`, check the source side on every create and revise, and check the target side through the one target-shape rule that pack preview shares
- [x] 1.2 Return row-level reference values, and build the key text in one function for forward and inverse resolution
- [x] 1.3 Carry the values through related, paths, filters, grouping, inverse, SQL `__ref`, warnings, inspect and import reports, and report `key` beside `value` for an unresolved composite value
- [x] 1.4 Require every mapped source field and every target key field to be readable
- [x] 1.5 Reset the inverse index when the mapping changes
- [x] 1.6 Show `key` in the normalized contract, and leave the field-grant digest of existing collections unchanged
- [x] 1.7 Update the manifest description that agents read, `docs/records.md`, the fix text of pack preview, and the downgrade section of `docs/release.md`

## 2. Proof

- [x] 2.1 End to end on a store: link by a two-field key with differing field names, read through it both ways, read a two-hop path whose second hop is composite, change the mapping, and show that withheld and missing rows read alike
- [x] 2.2 On a real model: an agent declares a two-field reference from the tool texts alone, maps the whole key when told to map one field, and writes the typed query that a refused path filter names
- [ ] 2.3 On the released build: a filter through a reference answers, and a composite reference resolves
