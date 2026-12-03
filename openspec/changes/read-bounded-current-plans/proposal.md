# Proposal

## Why

A fresh conversation can reach a Planning collection without reading the current items. The existing dated query reads the collection before filtering, which makes it unsuitable for a bounded first-answer lookup.

## What Changes

- Give the Planning query an explicit bounded read for a date window or a stable item identity.
- Return the current item version and the authorised detail needed to answer the question.
- Tell the assistant when the read is incomplete or unavailable.
- Check the first substantive reply on each client that claims support.

## Capabilities

### Modified Capabilities

- `planning` gains a bounded read for current plan questions.

## Impact

The bounded read uses the existing Planning query and collection store. It runs only when a caller selects it. Clients that lack the required clock, scope or query inputs report the missing information.
