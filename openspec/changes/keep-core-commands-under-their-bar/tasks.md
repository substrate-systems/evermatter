The first switch of `move-the-evermatter-core-to-rust` waits for sections 1 to 3. Section 4 closes with that switch.

## 1. Work counts in pull requests

- [x] 1.1 Count one read and one search case with Callgrind and with the `sys.monitoring` pair of D2, for Python and for the engine. Use both vault sizes, ten runs each, on two hosted runners. The small vault has 500 pages and the larger one 2,000.
  - Proof: the report shows the spread, the runner-minutes, whether an added full table scan passes D1's limits, and whether the counted reply equals the normal one. It names the choice by D2's limits.
  - Result: Callgrind for the engine. Python under Callgrind misses both limits, so Python uses `sys.monitoring` and the query plans.
- [ ] 1.2 Add the check and the CI job for the scoreboard's read cases, with the comparison against the anchor and the engine's cases for reads and records.
  - Proof: five branches fail for the stated reason: a read that visits every page, a new pass over all pages in recall that stays below the tolerance, an indexed query turned into a scan, a rise above 10% with a reason and no approval, and a timed poll added to a bound case. A test runs 60 small rises in a row, and the check stops them at the limit over the anchor. A comment-only branch and a branch with one added function call pass.
- [x] 1.3 List each sub-second command without a case, from the scope table. Each run of the check prints the list, and a longer list fails.
- [ ] 1.4 Add the rule to `AGENTS.md` in the pull request that makes the check required.

## 2. The installed judge

- [ ] 2.1 Add `implementation` to the call ledger row, and the live bar for every sub-second command to the latency contract.
- [ ] 2.2 Judge blocks from the ledger by D3's key, with start-up blocks apart.
  - Proof: tests replay a ledger with a restart in a block, a read and a write that share an internal command, a deep and an ordinary search, a fallback call, a burst of slow calls, and a command with too few calls.
- [ ] 2.3 Keep one open item for each missing command, and show it in the doctor check and the bootstrap advisory. Record the release in each ledger row.

## 3. The comparison and the return

- [ ] 3.1 Compare Python with the core in `shadow` after a miss, and store the result in the command's switch.
  - Proof: a service test slows the core on some calls, and Python keeps the read. With a slower Python the core serves again after all 60 calls, and the item stays open. The calls of the comparison close no item. A restart and a new release both keep the result.
- [ ] 3.2 Return a read after a `shadow` run of 60 calls with fewer than 8 slow ones.
- [ ] 3.3 Refuse to turn on a further command while an item of a core command is open, with the owner's override.

## 4. Closure, with the first switch

- [ ] 4.1 On an installed service, slow one core-served read on purpose. Confirm the alert, the comparison and the return.
- [ ] 4.2 Archive this change with `openspec archive`. Run the strict gate before and after.
