## 1. Reach the page

- [x] 1.1 Key a file name whose NFKC form the path grammar refuses, without a new separator, by its NFC form in the classifier and the folder lookup (design D1). Verify: in `tests/test_notes_with_unsafe_names.py`, a page named `Plan：notes.md` is read by path, id and title, found by search, edited in place and listed; red on `origin/main` with `NOT_FOUND`. A folder `Phase ⒈` is listed and its page is read.
- [x] 1.2 Carry such a page into a store vault. Verify: in `tests/test_vault_store_migration.py`, the migration stores `Plan：notes.md`, and the store vault reads and lists it; red on `origin/main`, where the store holds no row for it.
- [x] 1.3 Count the names that no door opens (design D3). Verify: in `tests/test_notes_with_unsafe_names.py`, a listing with `Ratio:draft.md` and a folder `Old drafts.` says it leaves out 2 entries and names neither, and a listing beside `_Governance.` says nothing; in `tests/test_vault_store_migration.py`, the migration report counts 1 `unsafe-name` skip.

## 2. Rename the page

- [x] 2.1 Make a move onto the page's own path give it the safe name of its file name, and refuse any other move to such a name with the safe name (design D2). Verify: in `tests/test_notes_with_unsafe_names.py`, the move reports `Plan：notes.md -> Plan notes.md`, keeps the id and rewrites the link; a taken target is refused with `DEST_EXISTS`, and a move to `Rollout：plan.md` is refused with `INVALID_PATH` that names `Rollout plan.md`. In `tests/test_vault_store_migration.py`, the store vault refuses a move to another folder's `Plan：notes.md` naming `Plan notes.md`, and its self-move keeps the page id.
- [x] 2.2 Refuse a delete, an append and an overwrite of such a page with a message that names the move onto its own path, and a new name with the safe name (design D1). Verify: in `tests/test_notes_with_unsafe_names.py`, each refusal says to move the page onto its own path, and `create_file` of `Launch：notes.md` names `Launch notes.md`.

## 3. Delivery

- [ ] 3.1 After the release that ships this change, sync the delta into `vault-file-naming` and archive the change.
