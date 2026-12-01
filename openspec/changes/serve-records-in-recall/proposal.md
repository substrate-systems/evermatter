# Serve current Records rows in recall

## Why

Recall never serves the rows of a Records collection. It sends a map and leads, and its only row reader returns one field of one row. In a store-held vault, which is the default, it returns nothing at all. A collection is reached only when the turn shares a word with its title, field names or claims. So a turn asking how the garden's seed stock stands can miss a collection that records exactly that state, and the agent then calls the state unknown or repeats older notes. People keep structured, current state in Records precisely so that it can be answered from. This change gives recall a row path. Reaching a collection from a turn that only describes it is a separate change, so this one alone does not fix a turn that never reaches the collection.

## What Changes

- Recall adds a `records` block. For each collection the turn reaches, it serves the newest rows: their keys, declared state fields and dates, when they were read, and the exact `query_records` call that reads the rest.
- Rows are served when the turn resolves the collection, routes to it through its claims, names it exactly by title or alias, or selects it as a method. A collection reached only through a weak route (a lexical partial, an ambiguous, carried or named match, a related lead or a skills-block turn item) gets a header and the call, not rows.
- Widening which turns reach a collection is a separate change, decided on evidence first.
- Rows are read through one shared, never-waited-for snapshot, under the caller's row admission and field plan, within a wall-clock deadline drawn from recall's budget. The block reports ready, partial, unavailable or skipped, and never shows a partial read as the whole.

## Capabilities

### Modified Capabilities

- `context-activation`: Recall serves a bounded digest of current rows for the Records collections a turn reaches.

## Impact

`recall_context` replies and hook-rendered context gain a `records` block. Records reads add a bounded, deadline-limited read session to recall. Tool descriptions and the shipped skill say what the block holds and when to call `query_records`.
