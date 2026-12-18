## Why

A person states goals in chat that no profile line holds, and agents treat them as conversation. Such a goal is never served, so no later session can be held to it, and the person has to state it again. The product already has the loop that turns new evidence into confirmed profile lines (`profile-curation`); a goal said only in chat never enters it.

## What Changes

- The profiles block's framing text (`about`) gains one instruction: when the person states or defends a lasting goal for a served domain that no served line holds, propose that line for the person to confirm; if they go on without confirming or declining it, save the goal as a unit on a compiled note whose `topics` hold that domain, in one of the categories that curation reads, which the sentence lists, within the capture value the response serves for that domain. A line the person declines is not saved.
- A goal saved that way, and only that way, is evidence for the existing `upkeep_profile_curation` item, which already proposes exact lines, waits for the owner's confirmation and keeps a dismissal until the evidence changes. Nothing new is stored, queued or decided.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `domain-profiles`: the profiles block's framing asks for a missing goal line.

## Impact

One sentence in the profiles block's `about`, which the service writes and the hook renders, and the scaffold's profile guidance. Detection is the connected agent's judgement steered by served text; the service adds no word list, model call or review kind. It works on MCP-only clients. It covers domains whose profile is served; a goal for a domain with no profile page is out of scope.
