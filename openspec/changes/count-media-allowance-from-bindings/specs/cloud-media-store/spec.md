## ADDED Requirements

### Requirement: Offload reads the owner total from the binding projection in store mode

In store mode, offload, its scan, the refusal status, upload admission and import window status SHALL read the owner total from the binding projection, which SHALL count what the owner census counts, except a page the store does not own, which it counts as of the last store sweep. Under the mutation boundary, offload SHALL walk no notes for the allowance and replay at most 256 audit rows. Under a hold it SHALL use a total only while the projection is current, reading it again if it moved.

#### Scenario: A save lands during admission

- **WHEN** a vault in store mode with an allowance binds 1,000 originals, and the owner saves a note while offload admits an original
- **THEN** the save commits without `MUTATION_BUSY`
- **AND** offload walks no notes for the allowance while it holds the mutation boundary

#### Scenario: A series of offloads reads the total for each member

- **WHEN** the worker offloads 500 filed originals in a row in store mode
- **THEN** each member's admission and publication check read the owner total from the projection, which includes the versions that earlier members published
- **AND** other writes run between two members

#### Scenario: A batch of offloads takes one census in file mode

- **WHEN** the worker offloads a batch of 500 filed originals in file mode
- **THEN** it reads the owner's references once for the batch
- **AND** each member's admission and publication check use that census with the versions that the batch has already published
- **AND** other writes run between two members

#### Scenario: The projection counts what the census counts

- **WHEN** live and Trash companions, two companions that share one version, and a confirmed displaced companion that names another version of the same original reference versions in the selected store, and one companion references another store
- **THEN** the projection's total equals the owner census's total
- **AND** the shared version counts once, the displaced version counts, and the other store's version does not count

#### Scenario: A write between admission and publication is counted

- **WHEN** another companion binds a new version after offload's admission and before its publication check
- **THEN** the publication check reads the total again and decides on the new total

#### Scenario: A lagging projection catches up before the hold

- **WHEN** 600 saves land between offload's admission and its publication hold
- **THEN** offload follows the audit trail until the projection lags by 32 rows or fewer, before it takes the hold, and a round that another follower wins does not end that catch-up
- **AND** under the hold it replays at most 256 rows and publishes without `MEDIA_STORE_BUSY`

#### Scenario: An upload that does not fit is refused while the projection lags

- **WHEN** in store mode saves bind new versions that the projection has not yet followed, and the owner uploads an original larger than what remains of the allowance after those versions
- **THEN** upload admission counts the audit trail's pending rows without the mutation boundary and refuses the upload with `MEDIA_ALLOWANCE_EXCEEDED`

#### Scenario: An upload checked before its body during a large backlog is answered busy

- **WHEN** in store mode the projection lags the audit head by more than 1,536 rows, and an upload that the allowance charges is checked before its body arrives
- **THEN** upload admission answers `MEDIA_STORE_BUSY` with a retry hint, does not admit the upload, and leaves its upload link usable
- **AND** once the projection has followed the backlog, a retry decides on the total at the store's head

#### Scenario: An upload whose body has arrived during a large backlog is admitted as unknown

- **WHEN** in store mode the projection lags the audit head by more than 1,536 rows, and an upload that the allowance charges is checked after its body has arrived
- **THEN** upload admission admits the upload as unknown
- **AND** offload checks the allowance again before it stores a byte of that original

### Requirement: A total that is not current makes offload wait

In store mode, when the binding projection is not current, offload SHALL return the job without spending an attempt, and status SHALL report the total as being counted. A note that the projection cannot count, such as one with a malformed or unbound stored reference, SHALL make the total unknown and be named, while the projection stays published. A failed rebuild SHALL record up to five notes where the media worker reads them. An unrelated save SHALL NOT clear a named note or start a rebuild.

#### Scenario: A projection that is not current makes offload wait without spending an attempt

- **WHEN** a migration's audit row withdraws the projection and offload runs before the rebuild publishes
- **THEN** offload returns the job with `MEDIA_STORE_BUSY`, its attempt count unchanged, and the job runs again after the queue's backoff
- **AND** the original stays local and status reports the total as being counted

#### Scenario: A reference that the census cannot count makes the total unknown

- **WHEN** a companion's stored reference is malformed, or names a stored version but binds no original
- **THEN** offload in the media worker process refuses with `MEDIA_ALLOWANCE_UNKNOWN` and names that companion

#### Scenario: An unrelated save does not clear a named note

- **WHEN** a companion that binds an original and does not parse makes the total unknown, and the owner then saves a note that holds no stored reference
- **THEN** the total stays unknown and names that companion, and no rebuild starts
- **AND** after the owner fixes the companion, the follow makes the total known without a rebuild

### Requirement: A broken note that can name no original is not counted

A note whose front matter does not parse SHALL count as holding no stored original, in the census and in the projection alike, when its text holds no field that names a stored copy or binds an original, and no escape that could spell one. It SHALL NOT make the total unknown or stop eviction. Every other note that cannot be read or does not parse SHALL make the total unknown and be named, and so SHALL a note that the projection bound to an original before it broke.

#### Scenario: A broken note that can name no original leaves the total known

- **WHEN** a note, live or in Trash, has front matter that does not parse, and its text holds no field that names a stored copy or binds an original
- **THEN** the total stays known, offload stores an original within the allowance, and eviction goes on
- **AND** neither breaking nor repairing the note starts a rebuild

#### Scenario: A broken note that may name an original keeps the total unknown

- **WHEN** the front matter of a note does not parse and its text holds such a field, plain or behind an escape
- **THEN** offload refuses with `MEDIA_ALLOWANCE_UNKNOWN` and names that note

#### Scenario: An export still treats a broken note as unread

- **WHEN** a companion's broken front matter names no original, and the original behind it is evicted
- **THEN** the archive still includes that original, from the version that the media ledger records

### Requirement: A follow stuck on one audit row names what stops it

In store mode, a follow that cannot pass one audit row for 3 passes and 10 minutes SHALL make the total unknown and name up to five notes or files that stop it, until a follow passes that row. While it stands, upload admission SHALL admit as unknown and SHALL NOT answer busy.

#### Scenario: A page that cannot be read stops the follow

- **WHEN** in store mode the follow lags at the same audit row for 3 passes over at least 10 minutes, because a page it must read cannot be read
- **THEN** offload refuses with `MEDIA_ALLOWANCE_UNKNOWN` and names that page, and upload admission admits an upload as unknown instead of answering busy
- **AND** once the page can be read, the next follow passes the row, the total is known again, and no rebuild runs

#### Scenario: A brief race is never named

- **WHEN** the follow lags at one audit row for fewer than 3 passes, or for less than 10 minutes
- **THEN** offload waits as for any lag and no page is named

### Requirement: The binding projection follows every change to the references in store mode

In store mode, every vault with a valid allowance SHALL keep the binding projection. It SHALL follow the audit trail for each page the store owns, and be current at its head whatever derived-row work raises the revision. A change that the trail cannot express SHALL make it not current. Pages the census walks but the store does not own SHALL be read at each rebuild and checked at each sweep; a save during that walk SHALL NOT withdraw it. A rebuild SHALL read pages outside the mutation boundary.

#### Scenario: An edit made while the service was stopped is counted

- **WHEN** in store mode the owner adds by hand a reference to a version that no other companion names while the service is stopped
- **THEN** the first store sweep after start imports the edit, and the projection follows it
- **AND** the total counts that version

#### Scenario: A rebuild completes while saves continue

- **WHEN** in store mode saves land while a rebuild reads the pages
- **THEN** the rebuild publishes at the audit position of the snapshot that it read, and the audit replay brings the projection to the store's head
- **AND** offload's next check finds the projection current

#### Scenario: A database restore reuses the followed audit position

- **WHEN** a database restore and later writes recreate the last followed audit row with different preceding changes
- **THEN** offload waits while the projection rebuilds from the restored store
- **AND** the new total counts the restored store's references

#### Scenario: A rebuild keeps a concurrent cache change

- **WHEN** a cache write lands after a rebuild prepares the replacement rows
- **THEN** the published cache includes that write and preserves byte identity only at the path that the identity proves
- **AND** readers see either the old projection and cache together or their replacements together
- **AND** the rollback package can read each retained filing receipt without adding a physical cache entry for it
- **AND** when the write deletes a raw cache row, only an independently recorded receipt for that row survives

#### Scenario: The service stops before a rebuild publishes

- **WHEN** the service stops with a partly built replacement
- **THEN** the media ledger still serves its published projection and cache
- **AND** the next rebuild does not treat the partly built replacement as published

#### Scenario: A page that the store does not own is counted

- **WHEN** a sync conflict copy of a companion names a stored version that no other page names
- **THEN** after the next store sweep the projection decides on that page as the owner census does

#### Scenario: A save's derivation leaves the projection current

- **WHEN** in store mode the owner saves a note and the derivation drain then raises the store revision
- **THEN** the projection is current once it has followed the save's audit row
- **AND** offload's next check publishes without `MEDIA_STORE_BUSY`, and eviction finds the projection current without a rebuild

#### Scenario: A save during the sweep's walk keeps the projection

- **WHEN** saves land on pages that the store owns while the store sweep reads the pages that it does not own
- **THEN** the check completes and the projection stays published

### Requirement: A count that stays unknown reaches the operator

`cellctl` SHALL raise one alert for a served cell with an allowance when the backups have reported its media count as unknown for more than 24 hours, in at least two reports in a row. The alert SHALL name the cell and carry no content. The time of the first unknown report SHALL survive a restart of `cellctl`. A known count SHALL resolve the alert, and so SHALL a cell that stops, is deleted, leaves the store or has no allowance. The alert SHALL NOT change what a pass does.

#### Scenario: A count that stays unknown raises one alert

- **WHEN** a served cell's backups report an unknown media count for more than 24 hours, and `cellctl` restarts in between
- **THEN** one alert names that cell
- **AND** the next backup that reports a known count resolves it

#### Scenario: A single unknown report raises none

- **WHEN** one backup reports an unknown media count and the next one reports a known count
- **THEN** no alert is raised
