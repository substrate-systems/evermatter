## Why

Cloud operators need to remove a single saved item at the account holder's request. Ordinary Trash keeps the item recoverable. The Source removal of a personal server needs the store and a confirmation page, and leaves older recovery points intact. The Cloud cells of today keep their pages in files, and the gateway has no such page yet. An account holder can ask for a removal at any time, so a run by the operator comes first. The page later replaces the owner's steps and keeps the rest.

## What Changes

- Add `evermatter cell-remove plan` and `apply` as a manually started platform Job for one account and one Cloud cell.
- Cover one note, Source or evidence file in either storage mode, with the pages that the product made from it and its Trash copies, including saves made before this release.
- Take the request and the answers from a note in the account, and the approval from the account holder's mail address. Encrypt the readable part of the plan to the account holder. The operator gets references, line ids, counts and digests, and no title, path or word.
- Build the state without the item on a new volume, prove it there and destroy the old volume.
- Make a clean backup, retire earlier snapshots and check when managed copies expire.
- Keep a backup copy that is older than a removal closed, unless the account holder agrees by mail that the item comes back.

## Capabilities

### New Capabilities

- `cloud-item-removal`: Plan, verify and carry out one operator-authorised removal from a Cloud cell.

### Modified Capabilities

None.

## Impact

The run stops one cell, and the plan says for how long. An approval has a wait, of 24 hours with an established second factor and of seven days without one, and it runs again when a later plan removes more than the approved one. The normal restore history starts at the clean backup after a successful run. Launch for each storage mode, files or store, depends on a disposable rehearsal. Production runs require permission for that run.

## Out of scope

- A cell whose volume has no key of its own. A cell on the old shared volume key is moved to its own key first. A cell on local storage waits, because no change has a task yet that builds a key for each volume there. The plan refuses both and says so.
- Repeating a removal inside an older copy. That copy stays closed, or the account holder takes the item back and asks again.
- A page in the account that shows the plan and takes the answers. Until then the account holder needs an age key, and the runbook gives the steps.
- Third-party notices. They need a separate decision and response process.
- Blocking access while retaining the item. That keeps the underlying bytes.
- Result events. The operator gives the account holder the result.
- Personal servers. Their backup and authority boundaries differ.
- Accounts so large that the cell would be away for more than 90 minutes. The plan refuses and says so.
- Single rows. Row history follows the collection contract.
- An item that is only in Trash. Its restore comes first.
- A Source or an Evidence page that shares its reference with another one. Its removal would change what the citations of it mean, so the plan refuses and names both.
- An item whose text a record holds, in its current or an earlier version. Record history cannot be edited, so the plan refuses and names the record, unless the owner answers that the text may stay there. A record that only refers to the item is no obstacle.
