# Proposal

## Why

The reply that starts a conversation built the due list and proved each promotion notice itself. On a large vault that takes longer than the reply may take, so the reply came late and without the list. A limit of one second on that read makes the reply fast, but a vault whose list needs longer would then never get one.

## What Changes

- **The background builds, the start reply reads.** The start reply takes the last build that the background finished for its reader, whatever its age. It is the kept build of the whole list, which the memory settings already read, with the same live checks, not a second one. Recall and write replies read only the items near their own pages, and build those each time, as before.
- **Where no finished build can answer, the reply builds the list itself.** It does that inside the second that it may take for the list, so also when a local client starts a process for each conversation and asks at once. A list that takes longer is cut, and the reply says `being_built`. Each reader has one such try in each process until one succeeds or the store closes, so a large vault costs one reply that second, not every reply. A reply never waits for a build of the background, of another reply or of another process. While the builds of its list fail or run late, it does not try.
- **The background builds before a conversation needs it.** When a server process starts, in either storage mode, it builds the list of the owner without connector limits, and before that the projection, when that is missing, unreadable or of an older version. That includes the process that a local client starts for each conversation. For every other reader, the first start reply asks for the first build. A command that runs once builds nothing in the background. From then on the background keeps the lists of the last four readers of each vault current: it builds them after a change of the projection or of the review state (a dismissal, a snooze, a delivered notice), at the next due time, and on the next day (UTC). The vaults of one host start the first build of a day at random moments of its first 15 minutes. One worker for each vault makes these builds. A store that closes cancels its planned ones.
- **The background pauses between builds.** It gathers changes for a minute. After its builds it pauses ten times as long as they took, and at least a minute, so that steady saves cost at most about a tenth of one processor core for each vault. A start reply that knows of a change asks for a build during that pause too. A build that failed is tried once more after five minutes, or after the pause when that is longer. A build that runs for longer than ten minutes counts as failed for the replies, and is logged once, when the next request for a build comes.
- **A reply never waits for another build.** When it knows of a newer change, it asks for a build and answers at once from the older list, with the time of that list in `as_of`. A read that fails or runs out of time asks for a build too, also when it is the first read of the reply. A list that is more than five minutes old with no known change also asks for one, and the reply carries no `as_of`.
- **A reader that something is withheld from learns nothing of hidden changes.** Whether anything changed, when the list was built and when the next item becomes due are facts of the whole vault. Such a reader never gets `as_of`. His start reply says `incomplete: later_changes_may_be_missing` each time that it carries a list, also when nothing changed or is due. A finding over several pages leaves his older list only when it changed in what he may see.
- **No finished list is its own answer.** `due_state_unavailable` says `being_built`, or `read_failed` when the last build of the list or the last rebuild of the projection failed. The guidance to the agent says what `being_built` and `as_of` mean, so neither reads as "nothing is due".
- **A release decision stays immediate.** Each reply asks again for every page behind the list, for the owner's queues, and for each promotion notice. A page that the reader can no longer read takes the items that do not hold without it off the list, and the other items stay, also the findings about the roles of the other pages. A page that is gone and a page that is withheld are one case, for the owner and for a guest, so that no reply tells a guest that a withheld page still exists. A page that was withheld from the build and that the reader can read now, or a changed right to the owner's queues, makes the kept build unusable: the reply builds the list anew as above, or says `being_built`. A build belongs to one reader: the audience, the purpose and the scopes that the reader's connector is denied. Two connectors of one owner with different limits never share a build. The memory settings get the same checks, so what they read no longer outlives a change of these limits.
- **The vocabulary counts are kept.** Each start reply counted every vocabulary over the stored rows of the whole vault. The rows of each count are now kept until the next commit to the store or the next derived rows. Who may see them is still decided in every reply.
- **A rebuild of the projection is in the log.** Its reason, each try and its end are logged at info level.

## Limits

- A fresh change is on the list one reply later, also in a small vault whose list is built in a moment: the reply after the change has the older list and asks for the new one, unless the background built it before.
- The first replies after the start of a server process can have no list, when the list takes longer than the second that a reply may use: they say `being_built` until the first build ends. For a reader other than the owner without connector limits, the background's build begins only with the first reply.
- A local client starts a server process for each conversation, and each process builds its own list. It usually asks for the start reply once. On a vault whose list takes longer than a second, a conversation that asks before the background's build has ended has no list. The first conversation of a vault without a stored projection has none either; the projection is then stored for the next one.
- A list that takes longer than one second to check again is cut, as before. The reply then carries no list, `budget.truncated` names `bootstrap.due_state`, and `due_state_unavailable` is absent. In store mode the checks decide pages in sets, so they cost far less than a build. In file mode with access rules each page behind the list is asked alone, so a list of very many items can reach that second. That vault then has no list in its start replies.
- An item that leaves an older list makes room for no other one: a further proposal, of which the list shows only the first few, and a finding over several pages that holds in another form without that page, come with the next build, which that reply asks for.
- A change of the projection or the review state by another process, such as the command line, plans no build. A dismissal takes its item off the list at once all the same, and the next start reply asks for the build.
- A reader that something is withheld from cannot tell a current list from an older one.
- A build that never ends blocks the later builds of its vault until the service restarts. The replies then keep their older list, or say `read_failed` without one.
- A change that neither the projection nor the review state records, such as an edited collection manifest, reaches the list only with the next build. No reply knows of it, so none carries `as_of` for it.
- A vault whose projection cannot be stored, for example because its state folder cannot be written, still builds the list in the reply. Nothing names the state that a kept build of it would come from.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `attention-queue`: the start reply takes the due list from the last finished build, or builds it itself in the time that it has when there is none, and an item that becomes due with no write is on the next build's list.

## Impact

- `src/evermatter/due_state.py`, `due_state_queue.py`, `promotions.py`, `review_state.py`, `commands.py`, `bootstrap_core.py`, `vocabulary/usage.py`.
- Out of scope: recall and write replies still build the items near their pages themselves; a restart still rebuilds the whole projection when any page changed after its last save; the last list is not stored over a restart.
