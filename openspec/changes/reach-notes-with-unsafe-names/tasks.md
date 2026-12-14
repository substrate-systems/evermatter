## 1. Reach the page

- [x] 1.1 Key a file name whose NFKC form the path grammar refuses, without a new separator, by its NFC form in the classifier and the folder lookup (design D1). Verify: in `tests/test_notes_with_unsafe_names.py`, a page named `Plan：notes.md` is read by path, id and title, found by search, edited in place and listed; red on `origin/main` with `NOT_FOUND`. A folder `Phase ⒈` is listed and its page is read.
- [x] 1.2 Carry such a page into a store vault. Verify: in `tests/test_vault_store_migration.py`, the migration stores `Plan：notes.md`, and the store vault reads and lists it; red on `origin/main`, where the store holds no row for it.
- [x] 1.3 Count the names that no door opens (design D3). Verify: in `tests/test_notes_with_unsafe_names.py`, a listing with `Ratio:draft.md`, a folder `Old drafts.` and an unreadable `Split＼name.md` says it leaves out 2 entries beside the 1 it could not open and names neither, and a listing beside `_Governance.` says nothing; in `tests/test_browse_listing_pages.py`, a paged listing whose cursor stops short counts `b:draft.md` on one page; in `tests/test_vault_store_migration.py`, the migration report counts 1 `unsafe-name` skip.

## 2. Rename the page

- [x] 2.1 Make a move onto the page's own path give it the safe name of its file name, and refuse any other move to such a name with the safe name (design D2). Verify: in `tests/test_notes_with_unsafe_names.py`, the move reports `Plan：notes.md -> Plan notes.md`, keeps the id and rewrites the link; a taken target is refused with `DEST_EXISTS`, and a move to `Rollout：plan.md` is refused with `INVALID_PATH` that names `Rollout plan.md`. In `tests/test_vault_store_migration.py`, the store vault refuses a move to another folder's `Plan：notes.md` naming `Plan notes.md`, and its self-move keeps the page id. In `tests/test_notes_with_unsafe_names.py`, a self-move of a page in `Phase ⒈` is refused, naming the folder and the rename on disk.
- [x] 2.2 Refuse a delete, an append and an overwrite of such a page with a message that names the move onto its own path, after the refusals that no caller can override, and a new file or folder name with the safe name (design D1). Verify: in `tests/test_notes_with_unsafe_names.py`, each refusal says to move the page onto its own path, `create_file` of `Launch：notes.md` names `Launch notes.md`, the folders `Fold：x` and `Stage ⒉` are refused naming `Fold x` and `Stage 2`, pages in `Sources/` and `Evidence/` answer `APPEND_ONLY` first, and an `Evidence/` page's append names the move, which then renames it. In `tests/test_vault_store_migration.py`, a store vault appends to `Plan：notes.md`.

## 3. Delivery

- [ ] 3.1 After the release that ships this change, sync the delta into `vault-file-naming` and archive the change.
