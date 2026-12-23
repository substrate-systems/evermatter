# Proposal

## Why

A caller that asks for a short recall does not get one. `max_chars` bounds the packet that the engine builds, and the skills list, the saving policy, the rows and the notices each have a bound of their own beside it. The connector then sends all of them, so the reply can be several times the size asked for. A client with a small limit cuts the reply at an arbitrary place, and nothing says what was lost.

## What Changes

- **The default connector reply fits `max_chars`**, notices, store block and escapes included. A reply that already fits stays byte for byte as it is, with two exceptions: it owes the saving policy, or the engine found leads and had room for none, which is a refusal (below).
- **What rides on every call yields first.** The general skills list, the map, the standing preferences and the long text of the saving policy go before the leads, rows, positions and rules that this turn reached.
- **The turn's own skills outlive the general list.** A skill or collection that fits this turn stays when the list becomes a count with the calls that list or find the rest. It stays only while it fits after everything that the turn reached, so a short reply often holds none.
- **A caller that does not hold the saving policy always gets it, whole or short.** It shortens to one sentence for each of its two settings, what may be saved unasked and what happens to queued relations, and never goes from a cut reply, also when the engine had no room for it. A refusal carries none. A later reply with room brings the whole.
- **A cut is visible.** `omitted` names each cut block, and `user_summary` and `limits` say in words that something missing may still be in memory. For cut rows they name `query_records`, because a page search does not find rows. When a rule in force was cut, `limits` says that rules may exist that the reply does not show.
- **What was cut was not delivered.** The continuity token, the served-context row and the once-only notices record only what the reply holds. So a later reply offers the block again, and holds more of it when it has more room. At the same size it repeats the same part.
- **A reply that would hold nothing of what the recall found is a refusal**, `RECALL_NEEDS_ROOM`, with a retry that has room.

REST, the CLI and `response_detail="full"` are unchanged.

## Capabilities

### Modified Capabilities

- `context-activation`: the default connector reply fits its size, names what it cut and records only what it delivered; the live saving policy may take a shorter form there.
- `vault-skills`: a reply without room for the catalogue keeps the turn's own items while they fit and counts the rest.

## Impact

- `src/evermatter/recall_fit.py` (new) cuts the released packet; `command_surface.bind_vault` calls it for `activate_context`.
- `served_context`, `working_set_runtime`, `vocabulary_delta`, `episode_nudge`, `working_set_learning` and `release_notes` each gain the small step that takes back, or holds, a record of delivery.
- `capture_carrier` adds a policy that is owed and that the engine left out; `prominence` gives two of its sentences a name. The policy's wording does not change.
- No tool argument, output schema, packet field from an engine or stored format changes. The reply gains one optional field, `omitted`.
- Out of scope: shorter wording of any block, a smaller default size, and the hook's rendered text, which has its own bound.
