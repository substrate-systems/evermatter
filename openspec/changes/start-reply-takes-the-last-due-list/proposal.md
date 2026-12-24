# Proposal

## Why

The reply that starts a conversation built the due list and proved each promotion notice itself. On a large vault that takes longer than the reply may take, so the reply came late and without the list. A limit of one second on that read makes the reply fast, but a vault whose list needs longer would then never get one.

## What Changes

- **The background builds, the start reply reads.** The start reply takes the last build that the background finished for its reader, whatever its age. It never builds. It is the kept build of the whole list, which the memory settings already read, with the same live checks, not a second one. Recall and write replies read only the items near their own pages, and build those each time, as before.
- **The background builds before a conversation needs it.** In store mode it builds the list of the owner without connector limits when the service starts. For every other reader, and for everybody in file mode, the first start reply asks for the first build. From then on the background keeps the lists of the last four readers of each vault current: it builds them after a change of the projection or of the review state (a dismissal, a snooze, a delivered notice), at the next due time, and on the next day (UTC). The vaults of one host start the first build of a day at random moments of its first 15 minutes. One worker for each vault makes these builds. A store that closes cancels its planned ones.
- **The background pauses between builds.** It gathers changes for a minute. After its builds it pauses ten times as long as they took, and at least a minute, so that steady saves cost at most about a tenth of one processor core. A start reply that knows of a change asks for a build during that pause too. A build that failed is tried once more after five minutes, or after the pause when that is longer. A build that runs for longer than ten minutes is logged once and counts as failed for the replies.
- **A reply that knows of a newer change waits only when that can help.** It asks for a build. When the last build took no longer than the time that is left, the reply waits for the new one, and hardly longer than the last one took. Otherwise it answers at once. Its answer is then the older list, with the time of that list in `as_of`. Only a reply that has no list at all waits until its own second ends. A read that fails or runs out of time asks for a build too, also when it is the first read of the reply. A read that is cut after the wait leaves the older list. A list that is more than five minutes old with no known change also asks for one, but the reply does not wait and carries no `as_of`.
- **A reader that something is withheld from learns nothing of hidden changes.** Whether anything changed, when the list was built and when the next item becomes due are facts of the whole vault. Such a reader gets neither `as_of` nor a longer wait. Each of his start replies says `incomplete: later_changes_may_be_missing`, also when nothing changed or is due. His first start reply has no list, because it does not wait for one. A finding over several pages leaves his older list only when it changed in what he may see.
- **No finished list is its own answer.** `due_state_unavailable` says `being_built`, or `read_failed` when the last build of the list or the last rebuild of the projection failed. The guidance to the agent says what `being_built` and `as_of` mean, so neither reads as "nothing is due".
- **A release decision stays immediate.** Each reply asks again for every page behind the list, for the owner's queues, and for each promotion notice. One different answer about a page withholds the whole list until the next build. A build belongs to one reader: the audience, the purpose and the scopes that the reader's connector is denied. Two connectors of one owner with different limits never share a build. The memory settings get the same checks, so what they read no longer outlives a change of these limits.
- **The vocabulary counts are kept.** Each start reply counted every vocabulary over the stored rows of the whole vault. The rows of each count are now kept until the next commit to the store or the next derived rows. Who may see them is still decided in every reply.
- **A rebuild of the projection is in the log.** Its reason, each try and its end are logged at info level.

## Limits

- The first replies after a restart can have no list: they say `being_built` until the first build ends. A large vault under load feels this longest. In file mode, and for a reader other than the owner without connector limits, that build begins only with the first reply.
- A list that takes longer than one second to check again is cut, as before. In store mode the checks decide pages in sets, so they cost far less than a build. In file mode each page is asked alone.
- A change of the review state by another process, such as the command line, plans no build. A dismissal takes its item off the list at once all the same, and the next start reply asks for the build.
- A reader that something is withheld from cannot tell a current list from an older one.
- A build that never ends blocks the later builds of its vault until the service restarts. The replies then keep their older list, or say `read_failed` without one.
- A change that neither the projection nor the review state records, such as an edited collection manifest, reaches the list only with the next build. No reply knows of it, so none carries `as_of` for it.
- A vault whose projection cannot be stored, for example because its state folder cannot be written, still builds the list in the reply. Nothing names the state that a kept build of it would come from.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `attention-queue`: the start reply takes the due list from the last finished build, and an item that becomes due with no write is on the next build's list.

## Impact

- `src/evermatter/due_state.py`, `due_state_queue.py`, `promotions.py`, `review_state.py`, `commands.py`, `bootstrap_core.py`, `vocabulary/usage.py`.
- Out of scope: recall and write replies still build the items near their pages themselves; a restart still rebuilds the whole projection when any page changed after its last save; the last list is not stored over a restart.
