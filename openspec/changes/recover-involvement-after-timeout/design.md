# Design

## Context

The saved involvement level shares the response that carries the session map, stance and skills.
A slow map can cost the hook the entire response.
The hook home already stores the last answer, including an explicit report that the person cleared their choice.

## Goals / Non-Goals

Recover the level inside the existing prompt budget and leave ordinary session retrieval available.
This change leaves the activation text, capture decisions, Stop hook and public tool arguments alone.

## Decisions

### Limit the smaller request to a retry or a saved Off refresh

The first fetch still asks for full context.
After a timeout, the next eligible fetch asks only for involvement if the shared answer is missing or due for refresh.
Use the same refresh interval as saved Off. The hook already discards session context during an Off refresh.
A recent answer leaves every prompt available for full context.
A second call on the same prompt would compete for its remaining budget.
Asking only for involvement on every prompt would starve the agent of changed session context.

### Negotiate the reply inside the existing REST call

Keep the session header, empty turn, attribution, continuity token and first credentialed lane.
A second header asks for the smaller reply. Older services can ignore it and supply a normal packet.
An added body field could make an older service reject the request.
The service honors the request only for a native hook's empty user turn without conversation.
It resolves the same saved preference inside the existing request and disclosure scopes.
It marks the reply as involvement only and skips session assembly.
If it cannot supply the block, it keeps the normal path.
The ordinary boundary still records and releases the response. A reply for the hooks alone needs no pending-save notice.
Neither reply may signal clearance when the preference read failed, even when the machine configuration supplies a usable level.
Only the request's own preference snapshot can establish clearance.

### Keep the hook as the only writer of local state

The prompt thread accepts a reply only before the deadline. The worker never writes.
For the smaller reply, the hook records only a valid level or an explicit clearance.
The hook keeps the delivery state and logs `session=cadence` when it emits the activation reminder.
A prompt silenced by Off emits no reminder and logs no nudge.
Only the time of a valid answer controls recovery. The file time also counts failed attempts to limit requests under Off.
As with other on-time replies, it ends the timeout run. The next eligible prompt asks for full context.

## Risks / Trade-offs

- A recovered service might have delivered a map on the retry. Only that prompt forgoes it.
- A service that cannot even read the preference in time still triggers the existing pause. The prior answer retains its normal expiry.
- Several sessions can reach the same refresh window together. Each uses its existing request and the same atomic writer.

## Migration Plan

1. Release the service and hook together. Mixed versions keep the ordinary fetch available.
2. Sync the hooks and use an isolated hook home with the installed client and its normal service.
3. Observe a full timeout followed by a marked reply within the original budget, including credential discovery.
4. Verify the stored source and both hooks’ resolution with the local fallback set to a different level.
5. To roll back, restore the previous hook package. The service defaults to full responses.
