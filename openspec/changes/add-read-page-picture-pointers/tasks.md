## 1. Read pointers

- [x] 1.1 Take the release-and-label core out of the search pointer builder, so a note hit and a page read share it.
- [x] 1.2 Add the pointers, the cut flag and the unchecked flag to the page read of a note, soft-failing.
- [x] 1.3 Prove each scenario at the read boundary, and prove the read latency before and after on one instrument.

## 2. Delivery

- [ ] 2.1 Merge, then archive this change with `openspec archive` so the requirement joins `picture-findability`.
