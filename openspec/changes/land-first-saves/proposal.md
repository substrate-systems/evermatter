# Proposal

## Why

A person who starts with an empty store meets refusals on ordinary first saves: a price in a new collection, a label on its first row, a to-do that is done. Each refusal costs a second call, and one of them loses something: the assistant leaves the sensitivity label out, and the row is stored as if nobody had judged it.

## What Changes

- The first row of a new collection keeps its `sensitivity` classes, and `new_fields` can add that field later.
- A finished plan item takes any commitment and horizon, as a cancelled one already does.
- A new row in a collection without value timelines may state the effective date that it holds in one of its fields.
- A label written as one word counts as a list of one.
- The inbox view of a new plan collection leaves out finished and cancelled items.
- Each active currency is a unit of its own quantity, and `€` names the euro. Nothing converts between currencies. The week, the month and the year are units too, and a month or a year does not convert to days.
- A symbol that is also another unit's name, such as `KGS` or `CUP`, is refused with the names to write, unless the field already declares one of the two units.
- A vault's own unit stays in force when the pack ships a unit with the same symbol or name. The registry warns of the overlap, and one bad row no longer puts the other units out of force.
- A replaced line takes the line type that the caller sent as its kind.
- The first page of an empty store records the reason that it stands alone when the caller gives one, so later edits do not ask again.
- The texts that led to a refusal say what is needed: the shipped plan statuses, a link that leads to no existing page, an unknown unit, and whose task it is to report a refused save.

## Capabilities

### Modified Capabilities

- `sensitivity-classification`: how a row declares its classes in a collection that lacks the field.
- `planning`: the state a completed item needs, and what a new inbox view shows.
- `records`: an effective date that the row holds, currencies and calendar units, the units that a refusal names, and a vault's own units beside a growing pack.
- `semantic-write-contract`: the first page records the reviewed-none decision that it carries, and a replacement line its type.

## Impact

- `relation_review`, `automatic_collection`, `record_memory`, `planning`, the unit vocabulary pack and its registry adapter, registry `remove`, the tool descriptions and the notice of refused saves.
- No stored row, collection or plan item changes. A vault overlay needs no edit: a unit that shares a symbol or name with a new shipped one keeps working under a warning.
- A vault unit whose key the pack now ships (`year`, `month`, `week` or a currency's key) keeps its meaning, so the shipped unit of that key is out of reach there until the owner removes the row.
- An amount of money for something, such as `€/month`, is refused with the currency to send. Another rate, such as `km/h`, stays an unknown unit. Before, a shipped time unit could be read out of either.
- Tool descriptions and refusal texts change. The replies of a search or a recall change in two places: the closing lines about refused saves, and the symbol of a unit that the vault has retired.
