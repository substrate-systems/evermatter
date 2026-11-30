# Tasks: resolve-every-link-to-a-node

## 1. Measure

- [x] 1.1 Add the `links` section to the relation census, with registry-defined page classes and unknown states.
- [x] 1.2 Add the in-process reach capture, the key-scored scorer and the stability scorer to `benchmarks/recall_parity`.
- [x] 1.3 Run the census and reach on main over a frozen snapshot, as the "before".

## 2. Records links

- [x] 2.1 Reproduce: a title and a path past the cold walk's cap warn `LINK_UNRESOLVED` today.
- [x] 2.2 Resolve path values by path and the page's own identity; resolve titles through the persisted name table when the borrow declines, under the warm resolver's spelling rules, with a parity test.
- [x] 2.3 Say "could not be checked now" for an unchecked value, and "no stable id yet" for a page without an identity.

## 3. Recall

- [x] 3.1 Rank collection links above generic links.
- [x] 3.2 Build entity backlinks as task candidates and measure them; remove them if they fail their gate.
- [x] 3.3 Gate 3.1 and 3.2 on their design D3 gates (reach, the 40-query control, budget gaps, per-query latency); remove a part that fails.

## 4. Report

- [ ] 4.1 Run the census and reach after, record both runs, and report to the owner before any bulk rewrite.
- [x] 4.2 Add a user note.
