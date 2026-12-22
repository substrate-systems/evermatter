# Proposal

## Why

A caller that asks for a short recall does not get one. `max_chars` bounds the packet that the engine builds, and the skills list, the saving policy, the rows and the notices each have a bound of their own beside it. The connector then sends all of them, so the reply can be several times the size asked for. A client with a small limit cuts the reply at an arbitrary place, and nothing says what was lost.

## What Changes

- **The default connector reply fits `max_chars`**, notices, store block and escapes included. A reply that already fits stays byte for byte as it is.
- **What rides on every call yields first.** The general skills list, the map, the standing preferences and the saving policy go before the leads, rows, positions and rules that this turn reached.
- **The turn's own skills stay.** A skill or collection that fits this turn survives the general list, which becomes a count with the calls that list or find the rest.
- **A cut is visible.** `omitted` names each cut block, and `user_summary` and `limits` say in words that something missing may still be in memory.
- **What was cut was not delivered.** The continuity token, the served-context row and the once-only notices record only what the reply holds, so a later reply sends the rest.
- **A status that cannot fit is a refusal**, `RECALL_NEEDS_ROOM`, with a retry that has room.

REST, the CLI and `response_detail="full"` are unchanged.

## Capabilities

### Modified Capabilities

- `context-activation`: the default connector reply fits its size, names what it cut and records only what it delivered.
- `vault-skills`: a reply without room for the catalogue keeps the turn's own items and counts the rest.

## Impact

- `src/evermatter/recall_fit.py` (new) cuts the released packet; `command_surface.bind_vault` calls it for `activate_context`.
- `served_context`, `working_set_runtime`, `vocabulary_delta`, `episode_nudge` and `release_notes` each gain the small step that takes back, or holds, a record of delivery.
- No tool argument, output schema, packet field from an engine or stored format changes. The reply gains one optional field, `omitted`.
- Out of scope: shorter wording of any block, a smaller default size, and the hook's rendered text, which has its own bound.
