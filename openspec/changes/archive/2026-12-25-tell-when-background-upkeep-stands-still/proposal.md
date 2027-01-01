## Why

In store mode the upkeep worker took its changes from the file registry, which nothing seeds there, so it waited for ever and no answer said so. An upkeep review kept listing the suggestions it had, as if the worker still ran.

## What Changes

- In store mode the worker takes its changes and page signatures from the vault store. The change `close-memory-loop` owns that requirement and is amended in place.
- A worker that may run and achieves nothing for two hours counts as standing still. The upkeep review says so, also when it lists items.
- The requirement on the review's reasons is split into short ones. Its rules are unchanged.

## Capabilities

### Modified Capabilities

- `command-surface`: the upkeep review reports a standstill beside the items it lists.

## Impact

`dreamer.py`, `dreamer_delta.py`, `upkeep.py` and the readers of a page signature. No table, no schema version and no setting changes. A sidecar with file signatures queues every page once.
