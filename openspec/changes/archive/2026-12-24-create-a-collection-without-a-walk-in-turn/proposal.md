# Proposal

## Why

The create of a collection must not take the place of a file collection. To check that, it walked the whole managed folder several times on the store thread, under the vault boundary. It also proved the whole chain of the store again at each step. Both grow with the vault, so in a large vault one create held every other save, and some were refused as busy.

## What Changes

- The thread that sends the create walks once, before the create gets its turn, and hands the listing over. This covers a records collection, a plan collection and a row save that starts its own collection.
- A save that puts a file collection in place after that walk names it to the listing.
- Under one hold of the boundary the chain is proved whole once, and after that only from the head that the hold proved.
- The checks refuse what they refused before.

## Capabilities

### Modified Capabilities

- `structured-collections`: where the create of a collection may walk the files, what its listing covers, and how often it proves the chain.

## Impact

- `collection_store/admission.py`, `authority.py`, `chain.py`, `runtime.py`, `governance/artifact_census.py`, `structured_collections.py`, `record_governance.py`, `request_side.py`, `writer_lease.py`, `state_migration.py`, `vault_store/batch.py`, `commands.py`.
- The answers, the stored data and the version lines stay as they are.
