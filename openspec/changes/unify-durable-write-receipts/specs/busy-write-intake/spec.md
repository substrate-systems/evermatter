## ADDED Requirements

### Requirement: An accepted save has a durable receipt before dispatch

The service SHALL persist a covered save and all inputs needed to resume it before a worker can take it or the response reports it accepted. It SHALL return one pollable reference for that save. A file in a Source batch SHALL stay outside acceptance until the service can retain and resume it. Authorisation and argument refusals that the service can decide at admission SHALL remain immediate.

#### Scenario: The store cannot take the write

- **WHEN** the collection store is occupied and a covered save passes admission
- **THEN** the service returns its accepted reference without waiting for the store to take it
- **AND** checking the reference reports the accepted state without claiming a canonical write

#### Scenario: A write needs an original that the service cannot retain

- **WHEN** a save has no file that the service can retain and resume
- **THEN** the service gives the specific input refusal and issues no receipt

#### Scenario: The service can keep only part of an attached Source batch

- **WHEN** some attachments cannot be acquired and other attachments have durable custody
- **THEN** the receipt covers the files in durable custody
- **AND** the receipt keeps the other files' specific acquisition refusals

#### Scenario: A save the command would refuse is not accepted

- **WHEN** the store is occupied and a save carries an input that the command's own validation refuses, such as a field value outside the collection schema, a row named by its record id where the edit needs its row id, or an episode entry over its length limit
- **THEN** the service returns that validation refusal at once, with the same code and remediation that commit would give
- **AND** it issues no receipt, so no failure appears later for the caller to miss

### Requirement: The same receipt resolves to one terminal outcome

The service SHALL settle each accepted reference as committed or failed with a reason. It SHALL treat unsettled commit evidence as unknown and never replay it automatically. A matching resend within the retry window SHALL return the same reference, including when it failed. The service SHALL verify current authority at receipt lookup and before application.

#### Scenario: The serving process exits before it responds

- **WHEN** the service has persisted an accepted save and exits before it responds
- **THEN** after restart a matching resend returns the same reference
- **AND** the server applies the save once or settles it with a failure reason

#### Scenario: The server cannot determine whether a write committed

- **WHEN** the service recovers a write whose canonical effect cannot be proved or ruled out
- **THEN** its reference reports a failed settlement with an unknown commit outcome
- **AND** a matching resend returns the same reference without executing another write
- **AND** the next save's notice does not claim that the unresolved save wrote nothing

#### Scenario: A caller guesses another caller's receipt

- **WHEN** a different account requests an accepted reference
- **THEN** the lookup yields the same response as a missing reference
- **AND** the receipt is absent from that caller's lists and failure notices

#### Scenario: A caller resends a write after an upgrade

- **WHEN** a matching save already has an outcome or an active claim under the previous version
- **THEN** the new version returns that outcome or claim state without accepting the same save again

#### Scenario: An earlier dispatcher can still execute the original write

- **WHEN** an ingress cannot prove that the earlier dispatcher has relinquished the original identity
- **THEN** the ingress does not use pre-dispatch acceptance for that identity
- **AND** rollback to inline execution still returns any existing intake receipt for a matching resend

### Requirement: Admission remains bounded under backlog

The service SHALL bound accepted work by its configured open-save count and retained bytes. Attachment preparations SHALL reserve capacity before writing bytes and transfer it to the receipt at acceptance. A save beyond either bound SHALL receive a retryable refusal before acceptance. Existing receipts keep their order and report the reason while a temporary dependency keeps them waiting.

#### Scenario: The queue is full

- **WHEN** the per-vault count or byte bound prevents admission
- **THEN** the caller receives the retryable refusal and no accepted reference
- **AND** the service can still settle receipts already in the queue

### Requirement: Every verified owner login learns of a failed save

When a queued save fails, the service SHALL tell the next admitted save of every verified owner login, not only the login that sent it. The originating login SHALL keep the full failure notice. Every other login SHALL receive the count, acceptance time, command and error code of each failed save, and SHALL NOT receive its reference, arguments or outcome details.

#### Scenario: A save from one client fails and another client saves later

- **WHEN** a save sent by one owner client fails and a different owner client makes its next admitted save
- **THEN** that response tells the second client that one save from another client failed, with its time, command and error code
- **AND** it withholds the failed save's reference and arguments

#### Scenario: The originating login saves again

- **WHEN** the login that sent a failed save makes its next admitted save
- **THEN** it receives the full failure notice with the reference it can check

### Requirement: Each login hears of each failure once

Each verified owner login SHALL receive each failure notice once. The service SHALL track delivery with one cursor per login over failed saves, so delivery cost does not grow with the number of logins times the number of failures.

#### Scenario: A login saves twice after a failure

- **WHEN** a login has received the notice for a failed save and makes another admitted save
- **THEN** the second response carries no notice for that failure

### Requirement: The owner list shows the newest failures

The local administrative intake list and the owner's queued-write review SHALL list failed saves newest first and SHALL page through the rest. A list cut at its limit SHALL say how many failed saves it left out.

#### Scenario: More failed saves wait than one page holds

- **WHEN** more failed saves wait than the list limit
- **THEN** the first page holds the newest failed saves
- **AND** the response gives the total and a continuation for the older ones

## MODIFIED Requirements

### Requirement: Only eligible saves are accepted

A save SHALL be accepted only when the intake is enabled, its drainer runs in the same process, the registry marks the command and operation as queueable, the caller is the owner without a delegated session, the request has a key, and its arguments fit within 4 MiB. The contention path requires `MUTATION_BUSY`, `MUTATION_WARMING` or `COLLECTION_STORE_BUSY` with `committed: false`. Ineligible saves SHALL keep the existing `MUTATION_BUSY` contract.

#### Scenario: An ineligible write keeps the busy refusal

- **WHEN** a `maintain_memory` write meets the same busy boundary
- **THEN** it returns `MUTATION_BUSY` with `committed: false` as before

#### Scenario: A protocol step keeps the busy refusal

- **WHEN** the owner sends an `episode_memory` `prepare` step, or a `capture_source` call that carries a capture reservation, while the boundary is busy
- **THEN** it returns `MUTATION_BUSY` with `committed: false` as before
- **AND** an `episode_memory` `record` sent in the same conditions is queued

#### Scenario: A delegated caller keeps the busy refusal

- **WHEN** a caller with a delegated authorization session sends an eligible save while the boundary is busy
- **THEN** it returns `MUTATION_BUSY` with `committed: false` as before

#### Scenario: A save without an idempotency identity keeps the busy refusal

- **WHEN** a REST save without an `Idempotency-Key` header meets a busy boundary
- **THEN** it returns `MUTATION_BUSY` and queues nothing

#### Scenario: A process without a drainer keeps the busy refusal

- **WHEN** a stdio server or the CLI meets a busy boundary on an eligible save
- **THEN** it returns `MUTATION_BUSY` and queues nothing

### Requirement: The intake stays off the uncontended path

On the contention path, uncontended saves SHALL skip intake storage except for retries, notices and legacy indexes. If the service cannot check for an earlier claim, it SHALL allow retry and report an unknown commit outcome. Pre-dispatch admission SHALL record a receipt before dispatch.

After setup, an idle drainer SHALL preserve vault identities and check for saves at most once every few minutes. It SHALL write only for bounded index, capacity and input maintenance.

#### Scenario: An unreadable intake store does not block an ordinary save

- **WHEN** startup did not establish claim coverage
- **AND** a subsequent private path check establishes that the intake database is absent
- **AND** the owner sends an eligible save while the boundary is free through the contention path
- **THEN** the save commits as it would without the intake

#### Scenario: An idle legacy store defers the retry index build

- **WHEN** a service starts on a legacy store with retained failures and no open saves
- **AND** pre-dispatch admission is off
- **THEN** startup does not scan the failures or write to the intake
- **AND** the first eligible save prepares the retry indexes and checks the retained failures before it can execute
