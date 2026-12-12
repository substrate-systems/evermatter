## 1. Coverage

- [ ] 1.1 Before spike 2's first run, map each item under "What spike 2 must settle" to the decision or task that covers it.
  - Proof: a table in this change's design maps every spike item. Task 2.2's proof requires it.
- [ ] 1.2 Before the first production task, map each item under "What the production store must settle" to a decision or task. An item that the final verdict removes records the reason.
  - Proof: a table in this change's design maps every production item. Task 4.1's proof requires it.

## 2. Spike 2: Arms A and B (after the bounded derivation slices and the disk code levers ship, as D1 names them)

Spike numbers stay in the owner's private evidence. Each task records its verdict here.

- [ ] 2.1 On a branch that never merges, build Arm B and its worker process, as spike items 1 to 5 and 9 to 11 set out.
  - Proof: the arms table of spike item 1 exists. A check reads the same durability settings from each arm's connection.
- [ ] 2.2 Run Arms A and B on the whole mix, with five repeats in alternating order on scratch vaults.
  - Proof: task 1.1's table maps every spike item. One report holds every metric of spike item 12 and every freshness measure of spike item 8, for each arm and repeat.
- [ ] 2.3 Judge Arm B against Arm A by spike item 12 on the whole mix. Record the outcome here as provisional: it guides preparation only (D1).
  - Proof: this task records the outcome and names the private report that holds its numbers.

## 3. Spike 2: Arm C, and the final verdict

- [ ] 3.1 When keep-saves closes S2, record here that Arm C does not run, with D1's reason, and skip 3.2 to 3.4. Compare task 2.2's measured build with main's store code and shipped levers. When they match, task 2.3's outcome is the final verdict. Otherwise run 2.2 and 2.3 again first.
  - Proof: this task names keep-saves' closure of S2, D1, and the build that gave the final verdict.
- [ ] 3.2 Once keep-saves ships S2, run the free-threading check of `move-store-hot-paths-to-rust` D4 again before building Arm C.
  - Proof: this task records the result and the modules that turned the GIL back on.
- [ ] 3.3 Build Arm C on the spike branch, with the same seams as Arm B.
  - Proof: the arms table of spike item 1 places every Arm C seam beside Arm B's.
- [ ] 3.4 Run all three arms with S2 in every arm's build, and judge them by spike item 12 on the stamped mix. This outcome is the final verdict, and it replaces task 2.3's.
  - Proof: this task records the outcome and names the private report that holds its numbers.

## 4. The production store (only after the final verdict, when a process arm wins)

- [ ] 4.1 After the final verdict of task 3.4 or task 3.1, revise this change's proposal, design and tasks for the winning arm. Add its spec deltas, and remove `skip_specs` from `.openspec.yaml`.
  - Proof: task 1.2's table maps every production item, and the strict gate passes.

## 5. Closure

- [ ] 5.1 Archive this change with `openspec archive` only after the final verdict of task 3.4 or task 3.1. When Arm A wins it, record the verdict and archive. Otherwise archive once group 4's production tasks have merged. Run the strict gate before and after.
  - Proof: the strict gate passes before and after the archive.
