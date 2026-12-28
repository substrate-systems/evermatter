# Proposal

## Why

The create of a collection must not take the place of a file collection. To check that, it walked the whole managed folder several times on the store thread, under the vault boundary. It also proved the whole chain of the store again at each step. Both grow with the vault, so in a large vault one create held every other save, and some were refused as busy.

## What Changes

- The thread that sends the create walks once, before the create gets its turn, and hands the listing over. This covers a records collection, a plan collection and a row save that starts its own collection.
- A save of the same process that puts a file collection in place after that walk names it to the listing. After a save of another process, and where an unknown folder appears on the new paths, the check walks as before.
- A save into a collection whose create still walks answers busy, by title and by path. Behind a create that the queue applies it queues.
- Under one hold of the boundary the chain is proved whole once, and after that only from the head that the hold proved.
- The checks refuse what they refused before, except a late declaration of another program or of a process that stopped (see the design's open points).
- A pack install creates its collections inside one save of its own, so it still walks in its turn.

## Capabilities

### Modified Capabilities

- `structured-collections`: where the create of a collection may walk the files, what its listing covers, and how often it proves the chain.
- `busy-write-intake`: what a save to a manifest path answers while a create of that path runs.

## Impact

- `collection_store/admission.py`, `authority.py`, `chain.py`, `runtime.py`, `governance/artifact_census.py`, `structured_collections.py`, `record_governance.py`, `request_side.py`, `writer_lease.py`, `save_answer.py`, `collection_refs.py`, `state_migration.py`, `vault_store/projector.py`, `commands.py`.
- The stored data and the version lines stay as they are. So do the answers, except that a save into a collection whose create still walks, and is not applied by the queue, answers busy at once, where it waited for the vault before.
