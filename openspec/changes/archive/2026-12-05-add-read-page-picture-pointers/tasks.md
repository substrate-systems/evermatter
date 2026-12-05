## 1. Read pointers

- [x] 1.1 Take the release-and-label core out of the search pointer builder, so a note hit and a page read share it.
- [x] 1.2 Add the pointers and the three flags to the page read of a note, soft-failing.
- [x] 1.3 Prove each scenario at the read boundary.
- [x] 1.4 Prove the read stays within its latency budget on a generated vault.

## 2. Delivery

- [x] 2.1 Installed acceptance: through a connector client, read a note that links photos and confirm the agent opens one.
  Outcome: on the first release carrying the change, a connector read of a note listed its linked photo, and the agent downloaded that photo from the list. Read just after a restart, the note said its pictures were not yet checked.
- [x] 2.2 Merge, then archive this change with `openspec archive` so the requirements join `picture-findability`.
