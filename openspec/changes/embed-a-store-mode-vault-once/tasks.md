## 1. One builder for each page

- [x] 1.1 The drain embeds the stored pages and the recall job plans no second sidecar; a test with an empty and with a filled sidecar encodes each page once
- [x] 1.2 The job embeds the files that the store does not own and leaves the drain's rows; a test adds, serves and removes such a file
- [x] 1.3 Recall is marked until both builders are done and while a backlog is owed; tests cover the start, the middle and the end of the pass, a file outside the store, and a backlog beside a few failing pages

## 2. Proof on a vault copy

- [ ] 2.1 A restored copy of a real vault, served with the recall job switched on, shows one sidecar and one encode for each page. The acceptance run shows it in the one start that it serves with that job, before its read pairs
