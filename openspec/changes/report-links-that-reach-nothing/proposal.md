## Why

Owners can inspect one collection's references. They need a health check across stored collections before deciding which row links to repair.

## What Changes

- Add the opt-in `row_link_reach` audit for declared references and links, including those in child tables.
- Report confirmed failures and say when a field or collection could not be checked.
- List links to unavailable collections with the rows that hold them.

## Capabilities

### Modified Capabilities

- `action-first-audit`: Report links that lead nowhere in declared fields of stored collections.

## Impact

The owner-only audit reads collections and borrows the published page index. It takes no new arguments and performs no writes.
