# Proposal

## Why

Five answers to a save or a read were not true at once. An edit by row id in a collection of files was queued although its value stood outside the declared list, and so was a create in a folder whose name no path may hold; both were refused later. A read by title denied a collection whose create was still queued. A note created with an entity type was told only that the type is unknown. The look-up of a Source for its correction held up every other save.

## What Changes

- An edit by row id in a collection of files is refused in the reply for a value that the declaration refuses, by the check that the commit uses.
- A create at a path that can hold no files is refused in the reply, whatever is queued.
- A read by title says that the collection is still being created, only to the login that sent the create.
- A creation with an entity type names the operation and the arguments that create the entity.
- The Source of a correction is looked up before the save takes its turn, and checked again where it commits.

## Alternatives

- Refuse every edit by row id early. Rejected: a refusal that reads the stored row can be wrong once an earlier save has run.
- Answer the read of a queued collection with no rows. Rejected: a later row would look lost.

## Capabilities

### Modified Capabilities

- `busy-write-intake`: which refusals come before queueing, and what a read by title says of a queued create.
- `note-type-registry`: the refusal of an entity type.
- `durable-source-capture`: when the Source of a correction is looked up.

## Impact

- No new error code, table or setting. The refused saves still keep their input.
