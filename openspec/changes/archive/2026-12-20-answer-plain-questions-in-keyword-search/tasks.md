## 1. Search

- [x] 1.1 Rank by BM25 on the content words when the caller sees no literal match, in file mode, store mode and the projected runtime.
- [x] 1.2 Put a superseded match's current successor before it, ahead of the limit cut.
- [x] 1.3 Keep a withheld page out of both decisions and out of the shared cache.
- [x] 1.4 Split a query into literal needles in one function, and use it for every literal match and excerpt.
- [x] 1.5 Add no successor to an exact lookup unless the successor holds the query.
- [x] 1.6 Mark a hit that does not hold the query, in both detail levels and for a restricted caller.
- [x] 1.7 Decide release for ranked pages only, at a depth that doubles while too few are visible.
- [x] 1.8 Say that a cut recall with no lead did not finish, and point its next step at search.

## 2. Texts

- [x] 2.1 Correct the search tool's help and the skill's recall reference, and rebuild the generated copies.
- [x] 2.2 Add the user note.

## 3. Proof

- [x] 3.1 Test each rule above through the search tool, as the owner and as a restricted caller, in both store modes.
- [x] 3.2 After release, ask one plain question in keyword mode on an installed service and confirm that its page comes back. The check passed on v0.252.0.
