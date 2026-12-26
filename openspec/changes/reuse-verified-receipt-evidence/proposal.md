## Why

A governed delete or recovery looks up receipts by id several times, and the vector drain verifies each producer chain again on every sweep. Each of these reads parsed and hashed every record of the whole history, so the cost grew with the history and was paid several times for one page while other writes waited.

## What Changes

- A process may reuse its verification of a receipt file after the same chain end. Delete, recovery, transition and drain reads first read and hash the bytes, every time.
- A kept file holds no record: only where the lines that carry an id or a manifest digest start, and one digest per critical intent. That is bounded memory, and past the bound a file is parsed again on each use.
- Each lookup still reads and hashes the whole history, and the lookups of appends and terminals do so under the writer lock.
- The marker reader keeps its earlier rule: on POSIX it skips a closed file whose attributes are unchanged. Ordinary reads run it while a delete or recovery is pending, and they must not cost more than before.
- One reader serves the lifecycle intents, the lookups of state transitions and the drain's recovery proof. It refuses a file that holds a record of another instance.
- A process that serves HTTP walks the history once in the background after it starts, so that the first delete or recovery finds the files verified.
- This amends D7a of `make-vault-store-canonical`. No reply and no stored format changes.

## Capabilities

### Modified Capabilities

- `disclosure-evidence`: adds the rule for reusing the verification of receipt evidence.

## Impact

- `src/evermatter/governance/receipts.py`, `src/evermatter/governance/lifecycle.py` and `src/evermatter/server_runtime.py`.
- Governed deletion and recovery, and every other `begin_event` caller: policy changes, token redemption and schema migration.
