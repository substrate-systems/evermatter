## Why

A person states goals in chat that no profile line holds, and agents treat them as conversation. Such a goal is never served, so no later session can be held to it, and the person has to state it again.

## What Changes

- The profiles block's framing text asks the connected agent, when the person states or defends a lasting goal for one of the served domains that no served line holds, to preview that line as a profile change and ask the person to confirm its exact words in the same turn.
- The episode recap gains a `goals` field: each goal the person stated in the session, with the profile line that holds it, or none. The service turns each goal with no line into a review item that carries a ready profile preview, so a goal missed in the turn is found later and stays visible until the owner confirms or dismisses it.
- Both respect the domain's capture value: advisory asks, off does not offer.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `domain-profiles`: the profiles block asks for a missing goal line, and the episode recap reports stated goals against the profile.

## Impact

Detection is the connected agent's judgement, steered by served text and read through a structured field; the service adds no word list and no model call. It works on MCP-only clients; hooks only reinforce. Profile pages still change only through the existing reviewed preview that the owner confirms.
