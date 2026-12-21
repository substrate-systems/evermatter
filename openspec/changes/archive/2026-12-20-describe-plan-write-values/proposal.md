## Why

An assistant needs the allowed Planning values and parent rules before it sends a save. The shared tool listing has a fixed size and serves callers with different registry access.

## What Changes

- Point the Planning write schemas to their argument help.
- Show the caller's available Planning values and parent rules in that help.
- Name the shipped sensitivity classes in the recap schema.
- Refuse invalid Planning values and a missing required parent before queueing a file-backed add when the bounded check confirms the writer's first refusal.

## Capabilities

### Modified Capabilities

- `command-surface` publishes write guidance from the same registries that govern a save.
- `busy-write-intake` checks the Planning rules of a file-backed add before queueing.

## Impact

The change extends the argument help and the bounded intake check. The writer still checks the declaration and item together when applying a save.
