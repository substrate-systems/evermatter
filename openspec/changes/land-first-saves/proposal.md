# Proposal

## Why

A person who starts with an empty store meets refusals on ordinary first saves: a price in a new collection, a label on its first row, a to-do that is done. Each refusal costs a second call, and one of them loses something: the assistant leaves the sensitivity label out, and the row is stored as if nobody had judged it.

## What Changes

- The first row of a new collection keeps its `sensitivity` classes, and `new_fields` can add that field later.
- A finished plan item takes any commitment and horizon, as a cancelled one already does.
- A new row in a collection without value timelines may state the effective date that it holds in one of its fields.
- Each active currency is a unit of its own quantity. Nothing converts between currencies. The week, the month and the year are units too, and a month or a year does not convert to days.
- A replaced line takes the line type that the caller sent as its kind.
- The first page of an empty store records the reason that it stands alone when the caller gives one, so later edits do not ask again.
- The texts that led to a refusal say what is needed: the shipped plan statuses, a link that leads to no existing page, an unknown unit, and whose task it is to report a refused save.

## Capabilities

### Modified Capabilities

- `sensitivity-classification`: how a row declares its classes in a collection that lacks the field.
- `planning`: the state a completed item needs.
- `records`: an effective date that the row holds, currencies and calendar units, and the units that a refusal suggests.
- `semantic-write-contract`: the first page records the reviewed-none decision that it carries, and a replacement line its type.

## Impact

- `relation_review`, `automatic_collection`, `record_memory`, `planning`, the unit vocabulary pack, the tool descriptions and the notice of refused saves.
- No stored row, collection or plan item changes. A vault overlay that already names a currency code as a symbol must rename it.
