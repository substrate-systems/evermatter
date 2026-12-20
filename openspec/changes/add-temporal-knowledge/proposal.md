## Why

A later correction can change the best answer about last spring. The store can still retain the earlier account.
Today a reader can follow a replacement chain but must reconstruct these two answers by hand.
An observation can also postdate the event it describes. A decision can follow several alternatives, new evidence and a change of constraints.

## What Changes

- Give `read_page` two distinct reads. `valid_at` asks what the evidence now says held on a day. `known_at` selects a committed revision by its recorded UTC transaction time. This clock cannot establish exactly when another reader saw the edit.
- Report indeterminate applicability when dates do not settle it. Report unavailable history when the store cannot prove an admitted version.
- Let a rich unit carry `observed_at` with its own precision. Keep event, publication, capture, observation, validity and revision dates separate.
- Link alternatives to an open question or a decision. Show the choice with its authored explanation, alternatives, constraints and evidence.

## Capabilities

### New Capabilities

- None. The existing page, relation, unit and evolution contracts own these reads.

### Modified Capabilities

- `semantic-write-contract` adds the temporal reads and the public observation date.
- `semantic-unit-language` governs observation time.
- `epistemic-relation-registry` declares the inverse pair for alternatives.
- `thinking-evolution` exposes structured decision trajectories alongside existing supersession chains.

## Impact

The parser, semantic writer, store reader, vocabulary pack, shared command surface, clients and capture guidance change.
Reuse retained interpretations, the audit index and the graph already in each vault. This change introduces no independent timeline store.
The new reads run only when requested. A missing historical capability leaves present-day reads available. No server model interprets claims.
Records keep their own field timeline. Planning continues to own intentions.
