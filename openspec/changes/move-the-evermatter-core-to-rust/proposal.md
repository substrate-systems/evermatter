## Why

A person's agent waits for Evermatter's core operations, and a recall that arrives after the agent's reply is of no use. One Python process runs every request thread, the store thread and the background passes under one interpreter lock. Moving single stages of a command to Rust does not remove that wait: Python still feeds each stage, each crossing between the two costs time, and the rest of the command keeps waiting for the lock.

This change moves whole commands. One Rust core serves each core command from its arguments to its reply, in a process of its own.

## What Changes

- **One Rust core serves the core commands.** It starts as the read engine and grows to hold the store writer, derivation, the indexes, governance, receipts and the MCP and REST protocol. `core-scope.md` assigns each public command to a piece.
- **Python stays for extension work.** Media pipelines, model-driven curation, connector imports and the terminal interface run as an extension process. The extension writes only by calling whole core commands.
- **Commands move one at a time, and each has an undo.** The undo gives the command back to Python and repairs what was derived. It does not change the text of a note, for which the earlier text is kept. Python stays warm as the oracle and the undo for a command until that command's Python path retires.
- **A switch ships `off` only until its command is proven.** Until then a service turns a command on for itself, on its own evidence (design D10). Once a read has served over an upgrade and every difference found is repaired, the next release ships it `on`, and its undo stays. Every command that stays `off` or in Python has a named harm (`core-scope.md`). It also has a date, or the step that it waits for when nobody can date that step.
- **Every public command has one latency class.** The latency contract names the commands that must answer in under a second, and the ancillary commands that are measured without a threshold. **BREAKING** for readers of the contract: `programme-public-warm` no longer covers every command.
- **The last step cannot be undone.** After the first schema migration that only the Rust writer performs, an older release cannot open the store. That step needs an explicit approval of its own.

## Capabilities

### New Capabilities

- `core-command-cutover`: how a public command moves from Python to the core, what proves it, and how it goes back.

### Modified Capabilities

- `request-latency-contract`: every public command has exactly one latency class. `bound-request-latency-across-surfaces` introduces this capability and is not archived yet, so the requirement here is an added one.

## Impact

- **Code.** New crates live under `native/`. The read door lives in `src/evermatter/read_door*.py`. `request_latency_contract.json` changes its operation lists now. Each later piece states its own code impact.
- **Changes that carry the pieces.** This change carries reads 1 itself (design D10). `move-store-writer-out-of-process` carries the writer. `judge-core-commands-on-the-installed-service` carries the judge of the installed service. The check that a pull request passes is a later change. Each other piece opens its own change when it starts.
- **Changes that this one affects.**
  - `move-store-hot-paths-to-rust` D1 stays true: no native module in the serving process opens a SQLite file. The core is a separate process.
  - `move-store-writer-out-of-process` loses three decisions (design D5).
  - `keep-saves-off-the-store-thread` does not start its S2, because the core replaces the code that S2 would split.
- **Platforms.** This release has wheels for Linux only. macOS and Windows follow later, and until then Python answers there. A Cloud cell stays on Python until its own peak and the engine's kernel limit fit the cell's memory grant together (design D19).
- **Stored data.** The store schema, the vault files and the sidecars stay the same for both implementations until the last step.
