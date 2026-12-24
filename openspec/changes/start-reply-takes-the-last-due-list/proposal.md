# Proposal

## Why

The reply that starts a conversation built the due list and proved each promotion notice itself. On a large vault that takes longer than the reply may take, so the reply came late and without the list. A limit on the time of that read makes the reply fast, but a vault whose list needs longer would then never get one. A restart also lost every finished list, and the first build after it competes with all other start-up work.

## What Changes

- **The background builds, the start reply reads.** The start reply takes the last build that the background finished for its audience, whatever its age. It never builds. A missing or older list, a changed release answer and a read that is cut each leave one request for a build. One worker for each vault runs these builds, the one that already refreshes the served list.
- **The reply names the time of an older list.** `as_of` is in the due block, and in the counts of the compact core, only when a later change may be missing.
- **No finished list is its own answer.** `due_state_unavailable` says `being_built`. A failed read still says `read_failed`.
- **A release decision stays immediate.** Before the list is served, the reply asks again for each page whose answer can have changed since the build: a page that a later commit changed, a withheld page, and every page once the policy, the grants, the audience or the purpose differ. One different answer withholds the whole list until the next build.
- **A restart keeps the list.** The last list of a caller who may see the whole vault is stored beside the due-state projection. After a restart, also after an upgrade that changed the projection, it answers with its time until the first build ends.
- **The vocabulary counts are kept.** Each start reply counted every vocabulary over the stored rows of the whole vault. The rows of each count are now kept until a write changes the graph. Who may see them is still decided in every reply.
- **A rebuild of the projection is in the log.** Its reason, each try and its end are logged at info level.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `attention-queue`: the start reply takes the due list from the last finished build.

## Impact

- `src/evermatter/due_state.py`, `due_state_queue.py`, `promotions.py`, `commands.py`, `bootstrap_core.py`, `reserved_paths.py`, `vocabulary/usage.py`.
- A new derived state file, `.due-state-last-list.json`, beside `.due-state.json`. It can be deleted at any time.
- Out of scope: recall still builds the list itself when no usable build is in memory; a caller who may not see the whole vault waits for one build after a restart; a restart still rebuilds the whole projection when any page changed after its last save.
