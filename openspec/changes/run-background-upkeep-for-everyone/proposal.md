## Why

The background worker that proposes upkeep (an alias, a missing link, two pages of one fact) is finished and off by default. So only a person who finds its setting gets its work.

## What Changes

- The worker runs by default, on a local service and in a Cloud cell. `off` and `paused` stop it as before.
- A value that is none of the three reads as `off`.

## Capabilities

### Modified Capabilities

- `resource-governance`: whether background upkeep runs when nobody set it.

## Impact

`dreamer_policy` and its texts. The worker's limits stay: it loads no model, writes no page, yields to every request of its own server, and spends at most one minute of processor time an hour after its first pass. Each server of a memory runs its own worker.
