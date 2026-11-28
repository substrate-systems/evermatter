## Why

A Records query can return a page too large for a client to present. The existing limit measures an intermediate rendering. It leaves the final MCP result larger than the limit.

## What changes

- Show the fields that identify and describe records on an ordinary unfiltered query. Report how many long-text columns the reply omits.
- Limit the bytes in each flat structured query reply. Return a continuation whenever more matching rows or row fragments remain.
- Let callers request exact values and reconstruct a row that exceeds a page.

## Capabilities

### Modified capabilities

- `records` gains a bounded response for the MCP tool `query_records`.

## Impact

This changes flat structured MCP replies. Explicit exports, saved views, aggregates, typed queries, derived dataset adapters and other transports keep their contracts. The change requires no migration.
