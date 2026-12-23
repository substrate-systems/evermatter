## 1. The installed judge

- [x] 1.1 Add `implementation` and the release to each call ledger row, and the live bars for the sub-second commands to the latency contract.
- [x] 1.2 Judge blocks from the ledger by D1's names and sides, with start-up blocks apart.
  - Proof: `tests/test_latency_judge.py` replays a restart in a block, a read and a write that share an internal command, a deep and an ordinary search, and a rotation. It mixes the calls of the core and Python at one in 6, 10 and 20, with either of them slow and then repaired.
- [x] 1.3 Show one state for each served name, with its counts, and count all slow and all refused calls of 14 days beside them.
  - Proof: one test for each state. Sixty slow calls in eight minutes on each of five days read `slow in bursts`, and 59 fast calls do not read `met`.
- [x] 1.4 Keep one open item for each side of a name that misses, and show it in the doctor check and the bootstrap.
- [x] 1.5 Close an item by D2's three rules only.
  - Proof: one test for each rule, and one for a core that is switched off. Others turn the ledger off for the service, turn it on again, and let a write fail.
- [x] 1.6 Say in the doctor check what a lost state file took with it.
  - Proof: a test for a missing, an unreadable and an older file, and one for a first start that says nothing. Another runs the doctor twice where only stdio servers ran.
- [x] 1.7 Give each name its own line in each text, and its own `close-item` target.
  - Proof: one test over every name of the surface, and one for two commands with one public name.
- [x] 1.8 Say `met` only of a full block whose p95 is within the bar.
  - Proof: one test compares the state with the p95 of the same 60 calls, for 1, 3, 4, 6 and 7 slow ones. From 4 on it reads `just under the mark`, and the doctor warns.
- [x] 1.9 Write a row for each recall over REST, with the hook's fetch and without text of the turn.
  - Proof: `tests/test_hook_fetch_rows.py` calls the real REST door: a fetch of the hook, another recall, a refused one, one with a wrong key, one of another caller, and one that the core handed back. It holds the append and sends 100 recalls, with the real queue, while it times the event loop.
- [x] 1.10 Let the hook tell with its next fetch how the earlier ones ended.
  - Proof: the same file runs the shipped hook against a loopback service that answers with and without context, that never answers, and that refuses. It damages and fills the hook's file, and lets another chat replace it during the read.
- [x] 1.11 Judge the hook's fetches, and the share that arrived in time, at the start of a chat and at prompts.
  - Proof: `tests/test_latency_judge.py` has one test each for both shares at both sides of 95%, for prompts that the hook gave up on while the service was fast, for a share that recovers, for prompts without context for each reason, for unknown ends, a clock that ran ahead, an older hook, an end that is told twice or before its row, a state that does not grow with the prompts, and an item that opens and closes. One test in `tests/test_hook_fetch_rows.py` goes the whole way from the hook to the count.

## 2. Closure

- [ ] 2.1 On an installed service, compare each state that occurs with the ledger rows behind it, and do the same for one item if there is one.
- [ ] 2.2 Archive this change with `openspec archive`. Run the strict gate before and after.
