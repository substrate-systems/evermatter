## Why

Owners can inspect one collection's references, but they cannot ask the vault health check which links across their collections lead nowhere.

## What Changes

- Add the opt-in `row_link_reach` audit. Report checked fields, failing rows and reasons for gaps in coverage.
- Keep completed results when a collection is busy, too large or runs out of time.

## Capabilities

### Modified Capabilities

- `action-first-audit`: Report links that lead nowhere in declared fields of stored collections.

## Impact

The owner-only maintenance audit reads collection rows and the published page index. It takes no new arguments, performs no writes and runs no models.
