## MODIFIED Requirements

### Requirement: A failed save on arrival keeps the hold

If an Evidence destination ticket from `upload_files` fails to save, the reply SHALL give the refusal and the handle redeemable by `save_evidence` until expiry.

#### Scenario: The agent can still keep the file

- **WHEN** the server refuses the save on arrival for an Evidence destination ticket
- **THEN** the send's reply names the refusal and carries the held `file`
- **AND** `save_evidence` with that `file` keeps it before the hold expires

## ADDED Requirements

### Requirement: A complete upload waits for a temporary refusal to clear

For a one-request Source or Evidence ticket carrying a save, the service SHALL retry eligible temporary refusals for up to 23 hours from arrival, leaving an hour before even the earliest successful claim can expire. One session SHALL keep the verified bytes, issuing authority, save arguments, arrival key and status name. The save SHALL stay out of the write queue.

#### Scenario: A complete file qualifies for a session

- **WHEN** the worker may act for the sender, the login has fewer than eight live arrivals and the disk has room above its floor
- **THEN** the service makes the part durable and publishes the session before the first save
- **AND** the first save, every retry and cancellation take the same session lock
- **AND** the service extends the ticket status, links or copies the part and flushes it before publishing one durable live record
- **AND** a stop before publication leaves the original hold and at most an orphan part that the sweep can remove or the next admission can replace
- **AND** a readable live record admits the session even if the directory sync reports an error after the rename

#### Scenario: The file arrives while the store is busy

- **WHEN** the service takes responsibility for the retry
- **THEN** HTTP 202 and the `waiting` status say in one sentence that the file arrived, it is not saved yet and the service will retry automatically until the stated deadline
- **AND** neither tells the sender to send or redeem the file
- **AND** the service keeps the verified bytes before the first save and throughout each retry, even if the temporary hold expires or cannot be restored
- **AND** neither the first refusal nor a retry creates a redeemable save or a separate pin
- **AND** if the hold quota or free space prevents a retry, the service tries again until the deadline
- **AND** the service saves it without a further request and the status reads `saved`

#### Scenario: The service restarts or the sender repeats the upload

- **WHEN** the service restarts with a save pending
- **THEN** one session resumes the save under the same authority checks as an upload in parts
- **AND** a stop while waiting for the store leaves the save free to run when the store is ready
- **AND** for files covered by duplicate lookup, sending the same file with a new ticket before or after the save creates no second Source
- **AND** protected Sources skip duplicate lookup, so a new ticket can store another copy

#### Scenario: The save outcome is uncertain

- **WHEN** a running attempt has no confirmed outcome, including after a stop or a failed outcome write
- **THEN** the service repeats only the same call under the original key, with the same handle and arguments and the same separate key for a renamed Evidence file
- **AND** the writer replays a completed result or a proven commit without a second write, even for a protected Source
- **AND** an automatic retry never replaces an unknown claim, including after a stop during the save itself
- **AND** without proof the status reads `unknown` with instructions to check again or discard the waiting copy
- **AND** the session keeps the part, its slot and reserved space until resolution, cancellation, loss of authority or the original deadline

#### Scenario: A waiting session wakes

- **WHEN** a timer or restart wakes a session
- **THEN** the live session record alone decides whether another save may run
- **AND** a failed timer read schedules another read with the usual back-off, capped at the last known deadline while it is still ahead
- **AND** a stale status or a failed status write cannot authorize an attempt
- **AND** a missing or expired ticket status cannot hide a session receipt or stop a retry
- **AND** a recovered receipt answers the send as saved, even when the first reply was uncertain
- **AND** an unreadable session asks the sender to check again before it reveals any held file
- **AND** a ticket outside this path stays readable if the session directory cannot be read

#### Scenario: A refusal needs a manual remedy

- **WHEN** a refused save needs a held file or a kept save for redemption
- **THEN** the worker durably ends retries with the intended intake reference before keeping the save
- **AND** the kept row alone owns its pin and is visible, redeemable and dismissible immediately
- **AND** after a stop a saved receipt or an applied row counts as saved, a kept row supplies the remedy, and otherwise the worker verifies the hold or rebuilds it from the part for a fresh hour
- **AND** the worker moves the record into receipts before publishing the held file, removing the part or releasing its reserved space
- **AND** after a stop beyond the move the existing sweep removes the leftover part and its reservation
- **AND** the worker checks the original deadline before rebuilding a hold and ends an unverifiable retirement as unknown at that deadline, removing its private bytes
- **AND** the private hold stays unavailable until retirement and is removed on success or cancellation

#### Scenario: The sender cancels a waiting copy

- **WHEN** the issuing login passes the status name to `cancel_uploads` while the file waits
- **THEN** the service records cancellation before removing the part and releasing its space
- **AND** cancellation cannot undo a save that already committed or deny an uncertain save
- **AND** a different login gets the same answer for a busy upload and an absent one
- **AND** a busy lock gives no acknowledgement of cancellation and no restart revives a cancelled session

#### Scenario: A retry can no longer run

- **WHEN** the personal server finds the issuing login ended, the deadline arrives or a failure ends the retries
- **THEN** the session checks the original save's replay evidence and releases its bytes
- **AND** proof of a commit or a stored result reads as saved, and only proof that nothing committed permits a failure to say the file was not saved
- **AND** if the outcome is still uncertain, including on cancellation, the status says "It may not have been saved; look for it before you send it again."
- **AND** a person sending again and uploads in parts retain their existing retry rules

#### Scenario: A Cloud cell resumes the save

- **WHEN** the cell has no login to check in the background
- **THEN** it checks the stored binding and current access as it does for an upload in parts

#### Scenario: The service cannot take over

- **WHEN** the sender lacks authority for a background save, the separate arrival limit is full, disk space runs out or admission fails before publication
- **THEN** the original one-request save runs with its ordinary hold, kept save and reply
- **AND** no session, part or automatic retry remains
- **AND** arrived files take no open upload slots, even when five files arrive together
