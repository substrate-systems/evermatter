## Why

A Records collection that claims a thing also holds rows about other things. Recall gave the thing the newest row of the whole collection, so it could carry another thing's place and date as its own current state.

## What Changes

- A claimed collection gives a thing its state only through a row that names it in the one field the collection declares as a row's subject: the subject link, else the presentation title, else a natural key of one field besides a date.
- With no such row, no state is taken from the collection.

## Capabilities

### Modified Capabilities

- `context-activation`: current state from a claiming collection needs a row that names the thing.

## Impact

Fewer state entries, never a wrong subject. The rows themselves stay in the reply's records as before.
