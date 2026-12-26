## MODIFIED Requirements

### Requirement: A failed save on arrival keeps the hold

If an Evidence destination ticket from `upload_files` fails to save, the reply SHALL give the refusal and the handle redeemable by `save_evidence` until expiry.

#### Scenario: The agent can still keep the file

- **WHEN** the server refuses the save on arrival for an Evidence destination ticket
- **THEN** the send's reply names the refusal and carries the held `file`
- **AND** `save_evidence` with that `file` keeps it before the hold expires

## ADDED Requirements

### Requirement: A complete upload waits for a temporary refusal to clear

For a one-request Source or Evidence ticket carrying a save, the service SHALL retry a failed or kept save when an upload session would retry it automatically. One session SHALL keep the verified bytes, issuing authority, save arguments, arrival key and status name. The save SHALL stay out of the write queue.

#### Scenario: The file arrives while the store is busy

- **WHEN** the service takes responsibility for the retry
- **THEN** HTTP 202 and the `waiting` status say in one sentence that the file arrived, it is not saved yet and the service will retry automatically until the stated deadline
- **AND** neither tells the sender to send or redeem the file
- **AND** the service saves it without a further request and the status reads `saved`

#### Scenario: The service restarts or the sender repeats the upload

- **WHEN** the service restarts with a save pending
- **THEN** one session resumes the save and checks the issuing login again
- **AND** sending the same file with a new ticket before or after the save creates no second Source

#### Scenario: The save outcome is uncertain

- **WHEN** the service cannot tell whether the save committed
- **THEN** it keeps the existing status check and starts no automatic retry

#### Scenario: A retry ends without a save

- **WHEN** the login ends before the retry or the session expires before the save can run
- **THEN** the status names the reason and the session releases its bytes

#### Scenario: The service cannot take over

- **WHEN** the separate limit for arrived files is full, disk space runs out or the transfer fails
- **THEN** the reply and status retain the refusal and the existing way to redeem the file
- **AND** arrived files take no open upload slots, even when five files arrive together
