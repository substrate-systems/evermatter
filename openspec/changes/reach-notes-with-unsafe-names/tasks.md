## 1. Reach the page

- [x] 1.1 Key a file name whose NFKC form the path grammar refuses, without a new separator, by its NFC form in the classifier and the folder lookup (design D1). Verify: in `tests/test_notes_with_unsafe_names.py`, a page named `Plan：notes.md` is read by path, id and title, found by search, edited in place and listed; red on `origin/main` with `NOT_FOUND`.
- [x] 1.2 Carry such a page into a store vault. Verify: in `tests/test_vault_store_migration.py`, the migration stores `Plan：notes.md`, and the store vault reads and lists it; red on `origin/main`, where the store holds no row for it.

## 2. Rename the page

- [x] 2.1 Make a move onto the page's own path give it the name that a new note of its title gets, and refuse any other move to such a name with the safe name (design D2). Verify: in `tests/test_notes_with_unsafe_names.py`, the move reports `Plan：notes.md -> Plan notes.md`, keeps the id and rewrites the link; a taken target is refused with `DEST_EXISTS`, and a move to `Rollout：plan.md` is refused with `INVALID_PATH` that names `Rollout plan.md`. In `tests/test_vault_store_migration.py`, the store vault's move keeps the page id.

## 3. Delivery

- [ ] 3.1 After the release that ships this change, sync the delta into `vault-file-naming` and archive the change.
