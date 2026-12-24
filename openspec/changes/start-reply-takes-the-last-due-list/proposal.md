# Proposal

## Why

The reply that starts a conversation built the due list and proved each promotion notice itself. On a large vault that takes longer than the reply may take, so the reply came late and without the list. A limit of one second on that read makes the reply fast, but a vault whose list needs longer would then never get one.

## What Changes

- **The background builds, the start reply reads.** The start reply takes the last build that the background finished for its reader, whatever its age. It never builds. This is the kept build that recall already reads, with the same live checks, not a second one.
- **The background builds before a conversation needs it.** It builds the list after a start of the service, after the projection changes, and when the passing of time alone makes an item due: the next due time or the next day. Changes that come close together take one build. One worker for each vault makes these builds.
- **A reply that knows of a newer change waits a little.** It asks for a build and waits for it until its own second ends. Then it answers from the older list and names the time of that list in `as_of`. A read that fails or runs out of time asks for a build too.
- **No finished list is its own answer.** `due_state_unavailable` says `being_built`, or `read_failed` when the last build failed. The guidance to the agent says what `being_built` and `as_of` mean, so neither reads as "nothing is due".
- **A release decision stays immediate.** Each reply asks again for every page behind the list, for the owner's queues, and for each promotion notice. One different answer about a page withholds the whole list until the next build. A build belongs to one reader: the audience, the purpose and the scopes that the reader's connector is denied. Two connectors of one owner with different limits never share a build. Recall gets the same checks, so its kept build no longer outlives a change of these limits.
- **The vocabulary counts are kept.** Each start reply counted every vocabulary over the stored rows of the whole vault. The rows of each count are now kept until the next commit to the store or the next derived rows. Who may see them is still decided in every reply.
- **A rebuild of the projection is in the log.** Its reason, each try and its end are logged at info level.

## Limits

- The first replies after a restart can have no list: they say `being_built` until the first build ends. A large vault under load feels this longest.
- A list that takes longer than one second to check again is cut, as before. The checks read kept release answers, so they cost far less than a build.
- A vault whose projection cannot be stored, for example because its state folder cannot be written, still builds the list in the reply. Nothing names the state that a kept build of it would come from.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `attention-queue`: the start reply takes the due list from the last finished build, and an item that becomes due with no write is on the next build's list.

## Impact

- `src/evermatter/due_state.py`, `due_state_queue.py`, `promotions.py`, `commands.py`, `bootstrap_core.py`, `vocabulary/usage.py`.
- Out of scope: recall still builds the list itself when no usable build is in memory; a restart still rebuilds the whole projection when any page changed after its last save; the last list is not stored over a restart.
