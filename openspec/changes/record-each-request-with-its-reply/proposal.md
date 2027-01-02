# Record each request with its reply

## Why

When an agent works from wrong or missing memory, nobody can reconstruct what it was shown. Evermatter keeps the references of the pages that a recall served (`served_context.py`) and one row per call without its words (the call ledger). The request and the reply as sent are gone as soon as the call ends, and so is what recall found and left out. For a coding agent on the owner's machine a local transcript fills part of that gap. For a chat app nothing does.

An owner who asks "what did this agent get, and what was missing?" should find the answer in one place, for any client.

## What Changes

- **A recording of calls that the owner can switch on.** While it is on, each call is kept with its request, its reply as sent, its client and its times. A call that failed, was refused or got no answer is kept too.
- **Why recall chose what it chose.** For a recall that the Rust core answers, the recording also holds each candidate, the stage that it reached and one reason where it stopped. "Did not match" and "matched, but no room" are separate.
- **Off until the owner says yes.** The owner switches it on in the owner page, after a warning and a second, explicit step. No connected agent has a tool for it. It ends by itself.
- **It stays in the vault's private state.** It never enters logs, metrics, error reports, Evermatter's backups, exports, search or recall.
- **A page and a command where the owner reads it.**

This change covers the service on an owner's own machine. It is built in two steps: requests and replies first, then the reasons.

## Capabilities

### New Capabilities

- `call-recording`: the owner's switch, what a record holds, the reasons of a recall, where the recording lies, how long it stays, how it is deleted and who reads it.

### Modified Capabilities

None. The call ledger still holds no words, and the served-context record keeps its job.

## Impact

- `native/read-engine`: a `trace` module in the front, and a collector in recall.
- Python, small parts only: the service manager names the recording's folder when it starts the front; the worker tells the front who called, with what kind of credential and which program answered, and passes the record's id on to the engine; `evermatter recording` starts the core's own command; the new file's name is registered as state that no backup takes.
- The Studio: one page.
- Depends on the front of the Rust core (`move-the-evermatter-core-to-rust`). The reasons depend on recall in that core.

## Out of scope

- **A Cloud cell.** It gets a change of its own, because three parts are missing there; the design lists them. Until then the switch does not exist in a cell.
- The final answer of an agent. Evermatter never receives it.
- Clients that start Evermatter as their own process, without the service.
- Changing what recall chooses.
- Scoring, views over many calls and any export to another system.
