## Status

`move-the-evermatter-core-to-rust` (its design D5) replaces three decisions of this change:
- The Rust arm's wait for `keep-saves-off-the-store-thread` S2.
- Derivation staying in Python.
- The rule that no production work starts before the spike's verdict.

A writer design with an independent critic replaces the spike's verdict. That design rewrites this change before any writer code starts. Until then, use only the two lists of what a store process must settle.

## Why

A save waits in the store queue. The store thread serves one turn at a time, so a save waits behind derivation, view and anchor turns before its own commit. The store thread also runs under the serving process's GIL, beside request threads and background work.

A store writer in a process of its own, with a separate worker for derivation and view ticks, could cut that wait. It would also keep a store crash out of the serving process. `move-store-hot-paths-to-rust` found that a Rust store could take only that shape, and moved the store's spike here. This change holds what that change's design found, so the spike and the production store start from it.

## What Changes

- **Spike 2 compares three store shapes.** Arm A is today's store thread. Arm B runs today's store code in a Python store process, and Arm C is a Rust store process. In Arms B and C, a Python worker process runs derivation and view ticks. The spike's code stays on a branch that never merges.
- **Arms A and B run after the in-process levers.** They run once the bounded derivation slices and the disk code levers have shipped, because Arm A's baseline must include them. Before S2 ships, they judge on the whole mix alone, and that verdict stays provisional.
- **Arm C waits for S2.** It runs only after `keep-saves-off-the-store-thread` ships its S2. If keep-saves closes S2, this change runs Arms A and B only. Every save then runs whole as Python save code, so a Rust writer cannot win.
- **What this change decides.** Spike 2 decides whether the store stays in the serving process, moves to a Python store process, or moves to a Rust store process. No production work and no archive start before the final verdict, from the last run that the triggers allow. The production store follows from it. The design lists what the spike and the production store must settle.

## Capabilities

### New Capabilities

None yet. The spike adds no contract. When a process arm wins, this change adds the production store's requirements before any production task starts.

### Modified Capabilities

None yet, for the same reason.

## Impact

- **Code.** Nothing on main changes before spike 2's verdict. The spike runs on a branch that never merges, on scratch vaults with no other reader.
- **Related changes.** `move-store-hot-paths-to-rust` moved this work here (its D1 and D6). `keep-saves-off-the-store-thread` owns the S2 split, and Arm C waits until it ships S2. `make-vault-store-canonical` owns the store schema and store mode, and its D14 drop rule binds kept view decisions. Arms A and B wait for two pieces of delivered work, the records inventory cost fix and the disk code levers. Neither has a change of its own.
