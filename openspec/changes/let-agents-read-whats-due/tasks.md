## 1. The page

- [x] 1.1 Read one page of the census by date across all collections, from the place of the last served row
- [x] 1.2 Keep the owner, ceiling and boundary refusals of the census, and its counts
- [x] 1.3 Give each row the collection and id that an edit takes, and name each collection's state and date fields

## 2. The tools

- [x] 2.1 Add `due` to `query_plan_items` in both tool lists, and raise the schema budget by the measured size
- [x] 2.2 Name the call in recall's agenda block, in Python and in the read engine

## 3. Proof

- [x] 3.1 Through MCP: page, complete a row, move a plan row and a Records row from the reply alone
- [x] 3.2 Each row once and in order at several page sizes, against the whole census
- [x] 3.3 A guest, an access ceiling and an unreadable boundary get no row
- [x] 3.4 A reply past its bound, a stopped read, a stale continuation and an unreadable store
- [ ] 3.5 See it answer on a real vault after the release, with a real model asked what is due choosing `due`; note the date, what was seen and how long a page took
