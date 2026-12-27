## Why

A bulk save names each refused row in its reply and keeps none of them when it runs directly. The same save sent while the vault is busy goes through the intake, ends `SAVE_INCOMPLETE` and keeps its input. So an agent that drops the refused rows of a direct bulk save loses them, and no review shows it.

## What Changes

- A direct `bulk_upsert` that leaves rows unsaved keeps one entry in the list of failed saves, with those rows only.
- A redeem of that entry which is partly refused again keeps the remaining rows in the same entry.
- The entry closes only when every row that it holds is saved.
- No held copy per row: decision 11 of the change that added bulk upsert stands.

## Impact

- Affected spec: `busy-write-intake`.
- Affected code: the end of a direct covered save (`writer_lease._settle_committed`), the kept intake and its redeem.
- This starts from a main that holds the pull requests 4495 and 4529, and merges after the first kind of save runs on the Rust engine.
