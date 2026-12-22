## Why

Core commands got fast and then slow again more than once, and each time a person noticed first. The nightly latency measurements report, but nothing acts on them. A timing on a hosted runner also varies too much to judge a pull request.

Two different faults make a command slow. It does more work, or it waits longer. More work shows as a count. A longer wait shows only on an installed service with its real load. This change checks each fault where it shows.

Today the live service has a latency bar for two of the sub-second commands. It records the others without one, so they can never miss.

## What Changes

- **A pull request is compared with its base.** One job counts the work of each core case at the base and at the head, on a small and a larger vault. More work than the tolerance needs a stated reason. A rise above 10%, worse growth with the vault, or a new pass over all pages fails without the owner's approval. The job also compares the head with a fixed older commit, so many small rises cannot add up. No count is stored or published.
- **Every sub-second command gets a live bar**, whether Python or the core serves it. The service judges its real calls from the call ledger, which survives a restart.
- **A confirmed miss opens one item.** The doctor check fails while it is open, the client's bootstrap names it, and it says on which release the command last met its bar.
- **A slow core read goes back to Python when Python is faster now.** The service compares the two on the same current calls. A save never moves by itself.
- **No further command moves to the core while a miss stands.** There is no merge freeze, because a freeze would also block the fix.

## Capabilities

### New Capabilities

- `core-latency-gate`: how the work of a core command is bounded in a pull request, how an installed service judges its commands, and what it does about a slow one.

### Modified Capabilities

None.

## Impact

- **Code.** The call ledger gains the implementation that served each call. `latency_watch.py` gains the judge, and the latency contract gains one live bar. A new check in `benchmarks/core_work` counts work and compares it.
- **CI.** One job on pull requests that change the package, the engine or their locked dependencies. Its limit is ten runner-minutes. A push to `main` counts the fixed older commit once and keeps the result in the CI cache.
- **Related changes.** `move-the-evermatter-core-to-rust` owns the stored switch for each command and orders this piece before the first switch. `latency-measurements.yml` keeps its nightly report. An earlier draft timed a reference vault on hosted runners. It never reached a stable reading, and this change replaces it.
- **Operations.** The doctor check lists each command with its verdict, and each command that went back to Python.
