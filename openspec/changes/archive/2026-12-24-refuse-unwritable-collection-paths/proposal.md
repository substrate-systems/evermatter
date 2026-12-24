# Proposal

## Why

A create accepted a collection folder whose name holds a colon or ends with a dot or a space. The rows were saved, but the reserved-path rules refuse to register the stage of a file in such a folder. That error ended the whole publication pass, so the files of every other collection waited too, and the service tried again for as long as it ran.

## What Changes

- A create, and its validation, refuse a manifest path or a `storage.source` that is not a canonical portable path. The error names the part and the character.
- A pending file that can never be written no longer fails its publication pass, and the service stops trying once no other file is pending.
- `inspect` and `doctor` name such a collection, the character and what to do.

## Capabilities

### Modified Capabilities

- `structured-collections`: which paths a new collection may have, and what happens to the files of an existing one.

## Impact

- The rule is the one that the graph's receipts already use; it now also says which part and character is at fault.
- An existing collection at such a path is read and changed as before. No new table or schema version.
