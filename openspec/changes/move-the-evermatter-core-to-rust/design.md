## Context

`serve-recall-from-a-catalogue-read-model` built Rust index tables that Python fed and followed. `move-store-hot-paths-to-rust` attributed the lexical stage and stopped, because the time sat outside the stages that a native call would replace. Both kept Python in charge of the command. Moving a stage leaves the crossings, the governance work and the interpreter wait where they were.

The interpreter wait is only one cost. Some passes do work that grows with the vault, and a port of such a pass stays slow in any language.

## Goals / Non-Goals

**Goals**
- Every sub-second command meets its latency row on the installed service, and stays there.
- A caller sees the same result from the core as from Python, including what a caller may not see.
- Every step before the last one can be undone by a setting.

**Non-Goals**
- No rewrite of the media pipelines, model-driven curation, the connectors or the terminal interface.
- No new product behaviour. A piece that must change behaviour names the change in its own proposal.
- No port of one-time migrations, file-mode synchronisation or measurement code. A piece ports what its commands need, not a module's line count.

## Decisions

### D1. Whole commands move, not stages

A command moves with everything between its arguments and its reply. No Python stage feeds the core, and no Python command commits rows through the Rust writer.

Alternative rejected: a PyO3 module in the serving process. It shares the interpreter lock. It also brings a second SQLite library into a process that already has the store open, which SQLite names as a cause of corruption.

### D2. The core is one process, and models run outside it

The core owns the writer, the indexes, governance and, at the end, the only listener. The encoder, the reranker and the Python extension run as supervised children. A model crash then cannot stop the writer or the listener.

### D3. Python is the oracle and the undo

Each command has a switch with three positions: `off`, `shadow` and `on`. The service stores the position for each command, and reads 1 builds that store.
- **Reads** run in shadow beside Python on live requests, and offline on a fixed corpus. The conformance scoreboard scores each case as matched, a difference with its class, or not ported.
- **Writes** never run in live shadow, because a rehearsed write would hold the store's write lock twice. A write command runs on twin fixture vaults instead. The canonical rows, the derived rows and the receipt content must be equal.
- A difference in what a caller may see blocks the switch.

### D4. One stored format, and a takeover that a drill proves

Both implementations read and write one schema version. Expression indexes in the store call a registered function, so the core carries an exact copy of it. A test compares the two on stored values and on generated edge cases before the core opens those indexes.

A drill runs before each release that touches the writer. The Rust writer runs a sequence of writes, Python takes the store over, its chain verifier and an integrity check pass, and Python serves the next write.

### D5. The writer's design replaces the store spike's verdict

`move-store-writer-out-of-process` waits for a spike that compares three store shapes. The core needs a Rust writer in any case, so three of that change's decisions no longer hold:
- Its Rust arm waits for `keep-saves-off-the-store-thread` S2. S2 does not start.
- It keeps derivation in Python. A whole write command includes its derivation.
- It starts no production work before the spike's verdict. A writer design with an independent critic replaces the verdict.

Its list of what a store process must settle stays, and becomes the input of that design. The design rewrites that change before any writer code starts.

### D6. Work that grows with the vault gets an incremental design first

A piece attributes its command's cost before it ports the command. A pass whose cost grows with the vault gets an incremental design inside the piece, and a critic checks it. The port of the old pass does not start.

### D7. The graph stays in the store's tables

The edges commit with the page that states them, and sensitivity spreads along them inside the same transaction. So the canonical graph stays in SQLite. The core serves reads from an in-memory index over those tables. Before the search piece builds it, an evaluation compares maintained embedded engines on fit, licence and measured cost. An adopted engine may hold only a derived index.

### D8. One latency class for each command, in the contract

The latency contract already holds every bar, so the class lives there and nowhere else. `programme-public-warm` lists the sub-second commands. `ancillary-public-observed` lists the others, without a threshold. A test fails when a public command is in neither row or in both. `core-scope.md` adds only the piece that moves each command.

`ordinary-write-warm` gains the sub-second writes that it left out.

Alternative rejected: a class field on the command definition in code. It would be a second home for a bar.

### D9. Order of the pieces

| Piece | Outcome | Depends on |
|---|---|---|
| Gate | A regression in a core command is caught in the pull request, or stays visible on the installed service until it is fixed | the scoreboard |
| Reads 1 | Page read and records query come from the core | none; its switch waits for the gate's check, judge and comparison |
| Reads 2 | Recall comes from the core, with the hook's session fetch | reads 1 |
| Reads 3 | Search comes from the core | reads 2, the graph evaluation |
| Writer design | A design that a critic passed, with the store spike's open items settled | attribution of today's writes |
| Writes 1 | Note writes come from the core | the writer design, the gate |
| Reads 4 | The other sub-second reads | reads 3 |
| Writes 2 | The other sub-second writes | writes 1 |
| Ancillary | Maintenance, governance and transfer commands | writes 2 |
| Protocol | The core is the listener, and the Python door process retires | all of the above |
| Retirement | Python's core paths go, and Python loads only as the extension | the owner's approval, and a soak for each command |

## Risks / Trade-offs

- **Two implementations of each command exist for a while.** Every behaviour change in that time lands in both, and the scoreboard fails a change that lands in one. Retirement ends this cost.
- **Exact governance parity is hard.** The core refuses any request that it cannot decide, and Python serves it. The terminal filter stays outside the core until the protocol piece, so the core does not check itself.
- **Three processes need more memory than one.** Each piece reports the resident size of all of them against the grant. The shadow stops under memory pressure.
- **A live fault may show only on a large vault.** Before a write command switches, the same case runs through both implementations on a copy of a real store, and the changed rows must be equal.

## Migration Plan

1. A piece merges with its switch `off`.
2. The switch goes to `shadow` for reads. Writes complete the twin-vault comparison and the takeover drill.
3. The switch goes to `on` in an ordinary release, when the command meets its conformance bar and its latency row.
4. To undo, set the switch to `off`. Python is warm and serves the next request. After a write command's undo, Python rebuilds the derived rows of every page that the core wrote.
5. The retirement piece removes a command's Python path after its soak.

## Open Questions

- Does the writer pass between the two implementations for each command, or do the core writes switch together? The writer design measures the cost of a handover and decides.
- Does a live write need a check of its canonical text beside the chain verifier and the derived-row audit? The writer design answers.
