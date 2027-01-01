# Proposal

## Why

A create accepted a collection folder whose name holds a colon or ends with a dot or a space. The rows were saved, but the reserved-path rules refuse to register the stage of a file in such a folder. That error ended the whole publication pass, so the files of every other collection waited too, and the service tried again for as long as it ran.

## What Changes

- A create, and its validation, refuse a manifest path or a `storage.source` at which this machine can write no file. The error names the part and the character.
- A publication pass leaves out a pending file that can never be written, so it costs other files nothing.
- `inspect` and `doctor` name such a collection, the character and what to do.

## Alternatives

- One rule for all platforms. Rejected: it would refuse names, such as `A|b` on Linux, whose files this machine writes today.

## Capabilities

### Modified Capabilities

- `structured-collections`: which paths a new collection may have, and what happens to the files of an existing one.

## Impact

- The rule is the one that the write path itself asks before it stages a file. On Windows it is the wider rule of the graph's receipts, which now also says which part and character is at fault.
- An existing collection at such a path is read and changed as before. No new table or schema version.
