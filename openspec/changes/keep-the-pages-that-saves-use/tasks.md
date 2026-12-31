## 1. The pages stay in place

- [x] 1.1 `needed_pages.refuse_removal` judges a path by the rule that owns it.
- [x] 1.2 The file delete, the folder delete and the move call it before the checks that a flag can answer, on both storages.

## 2. A missing page

- [x] 2.1 The writers read a listing through `needed_pages.read_listing`, and their replies carry its warning.
- [x] 2.2 The list of projects comes back from the trash, or starts again with a warning.
- [x] 2.3 `COLLECTION_NOT_FOUND` names the way back.

## 3. Starts and set-up

- [x] 3.1 A start puts missing shipped files back in a vault that the state record proves.
- [x] 3.2 `init --force` keeps the owner's files in `_Schema/`.

## 4. An unexpected error

- [x] 4.1 A covered save that ends in an uncoded error before its commit answers `SAVE_FAILED` and keeps its input.

## 5. Evidence

- [x] 5.1 Tests cover each page kind on file storage and in the single store, a removal by hand while the service runs, and two saves at once.
- [ ] 5.2 The merged change passes the pull-request tier.
