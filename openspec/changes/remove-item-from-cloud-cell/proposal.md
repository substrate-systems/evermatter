## Why

Cloud operators need to remove a single saved item at the account holder's request. Ordinary Trash keeps the item recoverable. The existing Source removal engine covers a personal store and leaves older Cloud recovery points intact.

## What Changes

- Add `evermatter cell-remove plan` and `apply` as a manually started platform Job for one account and one Cloud cell.
- Cover one note, Source or evidence file in either storage mode, with the pages that the product made from it and its Trash copies, including saves made before this release.
- Encrypt the readable part of the plan to the account holder. The operator works with line ids, counts and digests.
- Verify that other items survived, make a clean backup, retire earlier snapshots and check when managed copies expire.
- Replay recorded removals before any managed restore serves.

## Capabilities

### New Capabilities

- `cloud-item-removal`: Plan, verify and carry out one operator-authorised removal from a Cloud cell.

### Modified Capabilities

None.

## Impact

The Job can stop one cell. The normal restore history starts at the clean backup after a successful run. Launch on each storage mode depends on a disposable rehearsal. Production runs require permission for that run.

## Out of scope

- Cloud owner page. The operator handles the written request in this release.
- Third-party notices. They need a separate decision and response process.
- Blocking access while retaining the item. That keeps the underlying bytes.
- Result events. The operator gives the account holder the result.
- Personal servers. Their backup and authority boundaries differ.
- Single rows. Row history follows the collection contract.
- An item that is only in Trash. Its restore comes first.
- An item whose text a record holds, in its current or an earlier version. Record history cannot be edited, so the plan refuses and names the record, unless the owner answers that the text may stay there. A record that only refers to the item is no obstacle.
