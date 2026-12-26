## MODIFIED Requirements

### Requirement: A failed save on arrival keeps the hold

If an Evidence destination ticket from `upload_files` fails to save, the reply SHALL give the refusal and the handle redeemable by `save_evidence` until expiry.

#### Scenario: The agent can still keep the file

- **WHEN** the server refuses the save on arrival for an Evidence destination ticket
- **THEN** the send's reply names the refusal and carries the held `file`
- **AND** `save_evidence` with that `file` keeps it before the hold expires

## ADDED Requirements

### Requirement: A complete upload waits for a temporary refusal to clear

For a one-request Source or Evidence ticket carrying a save, the service SHALL retry eligible temporary refusals for up to 24 hours. One session SHALL keep the verified bytes, issuing authority, save arguments, arrival key and status name. The save SHALL stay out of the write queue.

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
- **AND** for files covered by duplicate lookup, sending the same file with a new ticket before or after the save creates no second Source
- **AND** protected Sources skip duplicate lookup, so a new ticket can store another copy

#### Scenario: The save outcome is uncertain

- **WHEN** the service cannot tell whether the save committed
- **THEN** the status read settles the outcome and the service starts no new save, even after a restart

#### Scenario: The worker checks who owns the save

- **WHEN** a timer or restart wakes a waiting session
- **THEN** it starts a save only if the status assigns that session the retry
- **AND** if the status is missing or unreadable, it keeps the file and checks again until the deadline
- **AND** if the status names a held file or a kept save, the worker verifies that remedy before releasing its copy

#### Scenario: A retry ends without a save

- **WHEN** the personal server finds the issuing login ended or the session expires before the save can run
- **THEN** the status names the reason and the session releases its bytes

#### Scenario: A Cloud cell resumes the save

- **WHEN** the cell has no login to check in the background
- **THEN** it checks the stored binding and current access as it does for an upload in parts

#### Scenario: The service cannot take over

- **WHEN** the sender lacks authority for a background save, the separate arrival limit is full, disk space runs out or the transfer fails
- **THEN** the reply and status retain the refusal and the existing way to redeem the file
- **AND** after admission the service checks the hold, renews it once if still live or restores it from its copy before offering redemption
- **AND** arrived files take no open upload slots, even when five files arrive together
