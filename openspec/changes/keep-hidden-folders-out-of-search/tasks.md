# Tasks

## 1. One rule for dot-named folders

- [x] 1.1 Reproduce the fault in file mode and in store mode with a foreign dot-named folder beside a part folder: search, the skill walk, the id backfill plan, a file event, and rows that an earlier release indexed.
- [x] 1.2 Add the rule to `vault.py` and use it in the search walks, the vault walk, the page and identity census, the scope checks for events and writes, the importer, and the relayout plan. Verify that the walk tests record a hidden folder as left out.
- [x] 1.3 Refuse a row of a hidden folder at search, and drop it at reconcile (in store mode: the store's rows at the watcher's sweep, the vectors at reconcile). Verify words, page list, units, identities, graph and vectors, in both modes.
- [x] 1.4 Apply the rule in the read engine's walk of loose files. Verify with its own tests that a part page still counts and a tool's copy does not.
- [x] 1.5 Add the user note.

## 2. Release

- [ ] 2.1 After the release, confirm on an installed package that a disposable vault with a foreign dot-named folder loses the old rows at the first sweep and reconcile, and that the part pages stay searchable.
- [ ] 2.2 Synchronize the delta into `live-index-freshness` and archive this change.
