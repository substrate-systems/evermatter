## Why

A person's agent waits for Evermatter's core operations, and an agent gives up on a recall that arrives after its reply. One Python process runs every request thread, the store thread and the background passes under one interpreter lock. Two earlier attempts moved single stages to Rust while Python still fed them, and neither made a command clearly faster. The wait sat in the crossings and in the rest of the command.

This change moves whole commands. One Rust core serves each core command from its arguments to its reply, in a process of its own.

## What Changes

- **One Rust core serves the core commands.** It starts as the read engine and grows to hold the store writer, derivation, the indexes, governance, receipts and the MCP and REST protocol. `core-scope.md` assigns each public command to a piece.
- **Python stays for extension work.** Media pipelines, model-driven curation, connector imports and the terminal interface run as an extension process. The extension writes only by calling whole core commands.
- **Commands move one at a time, and each has an undo.** Python stays warm as the oracle and the undo for a command until that command's Python path retires.
- **Every public command has one latency class.** The latency contract names the commands that must answer in under a second, and the ancillary commands that are measured without a threshold. **BREAKING** for readers of the contract: `programme-public-warm` no longer covers every command.
- **The last step cannot be undone.** After the first schema migration that only the Rust writer performs, an older release cannot open the store. That step needs the owner's approval of its own.

## Capabilities

### New Capabilities

- `core-command-cutover`: how a public command moves from Python to the core, what proves it, and how it goes back.

### Modified Capabilities

- `request-latency-contract`: every public command has exactly one latency class.

## Impact

- **Code.** New crates live under `native/`. `request_latency_contract.json` changes its operation lists now. Each later piece states its own code impact.
- **Changes that carry the pieces.** `serve-core-reads-from-a-rust-engine` carries the reads. `move-store-writer-out-of-process` carries the writer. `keep-core-commands-under-their-bar` carries the gate against regressions. Each other piece opens its own change when it starts.
- **Changes that this one affects.**
  - `move-store-hot-paths-to-rust` D1 stays true: no native module in the serving process opens a SQLite file. The core is a separate process.
  - `move-store-writer-out-of-process` loses three decisions (design D5).
  - `keep-saves-off-the-store-thread` does not start its S2, because the core replaces the code that S2 would split.
- **Platforms.** Linux, macOS and Windows get wheels. Hosted cells stay on Python until the core and the extension, measured together, fit the cell's memory grant.
- **Stored data.** The store schema, the vault files and the sidecars stay the same for both implementations until the last step.
