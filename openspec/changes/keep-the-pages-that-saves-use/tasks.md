## 1. The pages stay in place

- [x] 1.1 `needed_pages.refuse_removal` judges a path by the rule that owns it.
- [x] 1.2 In the schema folders only the list of projects and the shipped files stay; every other file goes as before.
- [x] 1.3 The file delete, the folder delete and the move call it before the checks that a flag can answer, on both storages.

## 2. A missing page

- [x] 2.1 The writers read a listing through `needed_pages.read_listing`, and their replies carry its warning.
- [x] 2.2 The list of projects comes back from the trash, or starts again with a warning.
- [x] 2.3 A save builds nothing in a folder that lost its content, and answers `VAULT_NOT_CONNECTED`.
- [x] 2.4 Each writer that keeps an audit entry passes the warning on.
- [x] 2.5 `COLLECTION_NOT_FOUND` names the way back.

## 3. Starts and set-up

- [x] 3.1 A start puts missing shipped files back when the state record and one of its lists are there.
- [x] 3.2 `init --force` keeps the owner's files in `_Schema/`.
- [x] 3.3 `evermatter setup` starts a vault only where nothing shows one, and says what to do elsewhere.
- [x] 3.4 `evermatter init --add-missing` adds only what is not there, and set-up names it.

## 4. An unexpected error

- [x] 4.1 A covered save that ends in an uncoded error before its commit answers `SAVE_FAILED` and keeps its input.

## 5. Evidence

- [x] 5.1 Tests cover each page kind on file storage and in the single store, a removal by hand while the service runs, a folder that lost its content, and two saves at once.
- [ ] 5.2 The merged change passes the pull-request tier.
