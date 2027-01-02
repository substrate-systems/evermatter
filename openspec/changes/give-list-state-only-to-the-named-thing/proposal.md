## Why

A Records collection that claims a thing also holds rows about other things. Recall gave the thing the newest row of the whole collection, so it could carry another thing's place and date as its own current state.

## What Changes

- A claimed collection gives a thing its state only through a row that names it in the one field the collection declares as a row's subject: the subject link, else the presentation title, else a natural key of one field besides a date.
- A key that is the thing's title with hyphens, such as `loft-boiler` for "Loft boiler", names it.
- With no such row the thing gets no current state at all. Its page's own status would pass for the current one while a list that is kept for the thing may say otherwise.

## Capabilities

### Modified Capabilities

- `context-activation`: current state from a claiming collection needs a row that names the thing.

## Impact

Fewer state entries, never a wrong subject. A thing that a list claims without a row about it loses the state that its page gives. The rows themselves stay in the reply's records as before.
