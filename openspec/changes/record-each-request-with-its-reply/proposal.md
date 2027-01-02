# Record each request with its reply

## Why

When an agent works from wrong or missing memory, nobody can reconstruct what it was shown. Evermatter keeps the references of the pages that a recall served (`served_context.py`) and one row per call without its words (the call ledger). The request, the reply as sent, and what recall found and left out are gone as soon as the call ends. A local transcript fills that gap for a coding agent on the owner's machine. For a chat app nothing does.

An owner who asks "what did this agent get, and what was missing?" should find the answer in one place, for any client, in their own vault.

## What Changes

- **A recording of calls that the owner can switch on.** While it is on, each finished call is kept with its request, its reply as sent, its client, its conversation where the client names one, and its times.
- **Why recall chose what it chose.** For a recall that the Rust core answers, the recording also holds each candidate, the stage that it reached (found, matched, ranked, fitted into the reply, released) and one closed reason where it stopped. Matching and fitting are separate stages.
- **Off for everybody until the owner says yes.** The owner switches it on in the signed-in owner page, after a warning and an explicit second step. No connected agent has a tool for it. It ends by itself.
- **It stays in the owner's own cell or on the owner's machine.** It never enters shared logs, metrics, crash reports, backups, snapshots, exports, search or recall.
- **A page where the owner reads it:** choose a client, a conversation and a call, and see the request, the reply, what was left out and why, and the calls that followed.
- **A call never waits or fails because of it.** The record is written after the reply has left. What cannot be kept is counted and shown as a gap.

The code lives in the Rust core, in the process that takes the connections. Python gets registry entries for the new file, and no logic.

## Capabilities

### New Capabilities

- `call-recording`: the owner's switch, what a record holds, the reasons of a recall, where the recording may lie, how long it stays, how it is deleted and who reads it.

### Modified Capabilities

None. The call ledger still holds no words, and the served-context record keeps its job.

## Impact

- `native/read-engine`: a new `trace` module, called from the front's record hook; recall hands over its candidates and reasons.
- `src/evermatter/reserved_paths.py`, `src/evermatter/cell_backup.py` and `infra/cellctl`: the new file's name, so that no backup, export or search takes it.
- The Studio: one page to switch the recording on and off and to read it.
- Evermatter Cloud: storage of its own for the recording, outside the cell's backup and snapshot, before anybody can switch it on there.
- Depends on the front of the Rust core (`move-the-evermatter-core-to-rust`). The reasons depend on recall in that core.

## Out of scope

- The final answer of an agent. Evermatter never receives it.
- Clients that start Evermatter as their own process, without the service.
- Changing what recall chooses. The recording only reports it.
- Scoring, dashboards over many calls and any export to another system.
