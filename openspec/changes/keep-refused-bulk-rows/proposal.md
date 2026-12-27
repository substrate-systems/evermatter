## Why

A bulk save names each refused row in its reply and keeps none of them when it runs directly. The same save sent while the vault is busy ends `SAVE_INCOMPLETE` and keeps its input, but that input cannot be redeemed. So an agent that drops the refused rows of a direct bulk save loses them, and no review shows it.

## What Changes

- A `bulk_upsert` that leaves rows unsaved keeps one entry in the list of failed saves, with those rows only, whether it ran directly, from the queue or as a redeem.
- A redeem that is partly refused again closes its entry and keeps the remaining rows in a fresh one, in one transaction.
- A later save closes the entry only when it holds every row of it, with changes only in the refused fields.
- No held copy per row: decision 11 of the change that added bulk upsert stands.

## Impact

- Affected spec: `busy-write-intake`.
- Affected code: the end of a covered bulk save, the kept intake, its redeem and its sweep.
- This starts from a main that holds the pull requests 4495 and 4529, and merges after the first kind of save runs on the Rust engine.
