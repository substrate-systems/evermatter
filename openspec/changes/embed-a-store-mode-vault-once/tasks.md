## 1. One builder for each page

- [x] 1.1 The drain embeds the stored pages and the recall job plans no second sidecar; a test with an empty and with a filled sidecar encodes each page once
- [x] 1.2 The job embeds the files that the store does not own and leaves the drain's rows; a test adds, serves and removes such a file
- [x] 1.3 Recall is marked until both builders are done and while a backlog is owed; tests cover the start, the middle and the end of the pass, a file outside the store, and a backlog beside a few failing pages

## 2. File mode

- [ ] 2.1 The recall job leaves out pages with an open semantic receipt or an unfinished embeddings component when the serving sidecar holds the build's space; a test files generated pages, starts the job before the queue is empty and counts one encode for each distinct text
- [ ] 2.2 The cutover waits while the live queue owes more than one job batch; tests cover a queue that empties, a page that waits for a changed input, a page saved again during the build, and a build for another model that encodes every page

## 3. Proof on a vault copy

- [ ] 3.1 A restored copy of a real vault, served with the recall job switched on, shows one sidecar and one encode for each page. The acceptance run shows it in the one start that it serves with that job, before its read pairs
