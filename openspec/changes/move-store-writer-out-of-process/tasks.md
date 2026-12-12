## 1. Coverage

- [ ] 1.1 Cover every item that the design lists under "What spike 2 must settle" and "What the production store must settle". Map each spike item to a decision or task before spike 2's first run. Map each production item before the first production task starts. An item that the verdict removes records the reason.
  - Proof: a table in this change's design maps each listed item to the decision, task or reason that covers it. The strict gate passes.

## 2. Spike 2: Arms A and B (after the bounded derivation slices and the disk code levers ship)

Spike numbers stay in the owner's private evidence. Each task records its verdict here.

- [ ] 2.1 On a branch that never merges, build Arm B and its worker process, as spike items 1 to 5 and 9 to 11 set out.
  - Proof: the arms table of spike item 1 exists. A check reads the same durability settings from each arm's connection.
- [ ] 2.2 Run Arms A and B on both save mixes, with five repeats in alternating order on scratch vaults.
  - Proof: one report holds every metric of spike item 12 and every freshness measure of spike item 8, for each arm, mix and repeat.
- [ ] 2.3 Judge Arm B against Arm A by spike item 12's verdict rules, and record the outcome here.
  - Proof: this task records the outcome per mix and names the private report that holds its numbers.

## 3. Spike 2: Arm C (only after keep-saves ships S2)

- [ ] 3.1 When keep-saves closes S2, record here that Arm C does not run, with D1's reason, and skip 3.2 to 3.4.
  - Proof: this task names keep-saves' S2 decision and D1.
- [ ] 3.2 Run the free-threading check of `move-store-hot-paths-to-rust` D4 again before building Arm C.
  - Proof: this task records the result and the modules that turned the GIL back on.
- [ ] 3.3 Build Arm C on the spike branch, with the same seams as Arm B.
  - Proof: the arms table of spike item 1 places every Arm C seam beside Arm B's.
- [ ] 3.4 Run all three arms with S2 in every arm's build, and judge them by spike item 12 on the stamped mix.
  - Proof: this task records the outcome and names the private report that holds its numbers.

## 4. The production store (only after a process arm wins)

- [ ] 4.1 Revise this change's proposal, design and tasks for the winning arm. Add its spec deltas, and remove `skip_specs` from `.openspec.yaml`.
  - Proof: task 1.1's table maps every production item, and the strict gate passes.

## 5. Closure

- [ ] 5.1 When Arm A wins, record the verdict and archive this change with `openspec archive`. Otherwise archive it once group 4's production tasks have merged. Run the strict gate before and after.
  - Proof: the strict gate passes before and after the archive.
