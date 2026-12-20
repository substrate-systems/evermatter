## Why

A person states goals in chat that no profile line holds, and agents treat them as conversation. Such a goal is never served, so no later session can be held to it, and the person has to state it again. The product already has the loop that turns new evidence into confirmed profile lines (`profile-curation`); a goal said only in chat never enters it.

## What Changes

- When a person states or defends a lasting goal missing from a served profile, the agent offers exact words for the line.
- The agent waits for the person's reply before saving automatically, even under silent capture. It never saves a declined line.
- If the person moves on, the agent saves evidence for profile curation where the domain permits it. The owner still confirms any profile edit.
- A direct request to save follows the existing explicit write rules without a second request for confirmation.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `domain-profiles` governs the offer and the timing of the save.
- `agent-bootstrap-contract` defers same-turn capture for a goal the agent offers as a profile line.

## Impact

The profiles block, capture guidance and native reminder agree on when to save. The hook renders the served profile text.
The connected agent judges whether a goal qualifies. The same guidance reaches MCP-only clients without a new service call.
Goals for a domain without a served profile remain outside this change.
