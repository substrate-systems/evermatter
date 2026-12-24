## 1. The installed judge

- [x] 1.1 Add `implementation` and the release to each call ledger row, and the live bars for the sub-second commands to the latency contract.
- [x] 1.2 Judge blocks from the ledger by D1's names and sides, with start-up blocks apart.
  - Proof: `tests/test_latency_judge.py` replays a restart in a block, a read and a write that share an internal command, a deep and an ordinary search, and a rotation. It mixes the calls of the core and Python at one in 6, 10 and 20, with either of them slow and then repaired.
- [x] 1.3 Show one of four states for each served name, with its counts, and count all slow and all refused calls of 14 days beside them.
  - Proof: one test for each state. Sixty slow calls in eight minutes on each of five days read `slow in bursts`, and 59 fast calls do not read `met`.
- [x] 1.4 Keep one open item for each side of a name that misses, and show it in the doctor check and the bootstrap.
- [x] 1.5 Close an item by D2's three rules only.
  - Proof: one test for each rule, and one for a core that is switched off. Others turn the ledger off for the service, turn it on again, and let a write fail.
- [x] 1.6 Say in the doctor check what a lost state file took with it.
  - Proof: a test for a missing, an unreadable and an older file, and one for a first start that says nothing. Another runs the doctor twice where only stdio servers ran.
- [x] 1.7 Give each name its own line in each text, and its own `close-item` target.
  - Proof: one test over every name of the surface, and one for two commands with one public name.

## 2. Closure

- [ ] 2.1 On an installed service, compare each state that occurs with the ledger rows behind it, and do the same for one item if there is one.
- [ ] 2.2 Archive this change with `openspec archive`. Run the strict gate before and after.
